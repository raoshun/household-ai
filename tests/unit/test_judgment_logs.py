"""スライス D: 判断ログ judgment_logs の保存経路 (契約 決定 2.8 / README §11.6).

tool 実行で適用した rule_id+version を turn 単位で蓄積し、ターン終了で
judgment_logs へ 1 行保存する。README 列の version は applied_rules_json 側に
込める (0001 comment の差異 D-01)。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.agent.permissions import PermissionBroker
from app.clock import tokyo_now
from app.config import Settings
from app.db.database import connect, init_database
from app.models.rule import (
    RuleBody,
    RuleCategory,
    RuleFrontMatter,
    RuleStatus,
    RuleType,
)
from app.repositories import rule_repository
from app.services.agent_tools import AgentRuleContext, build_agent_rule_tools
from app.services.audit import AuditTrail
from app.services.chat import ChatService, Thread
from app.services.judgment_logs import JudgmentLogStore, TurnJudgmentRecorder

DB_ARGS = ("conversation-1", "session-1")


@pytest.fixture
def db_fixture(tmp_path: Path):
    data_dir = tmp_path / "data"
    db_path = data_dir / "household.db"
    rules_root = data_dir / "rules"
    conn = init_database(db_path)
    yield db_path, rules_root, conn
    conn.close()


def _seed_rule(conn, rules_root: Path, title: str) -> str:
    now = tokyo_now()
    front_matter = RuleFrontMatter(
        id="server-assigned",
        title=title,
        category=RuleCategory.PARENTING,
        status=RuleStatus.PENDING_APPROVAL,
        version=1,
        rule_type=RuleType.PRINCIPLE,
        applicable_to=["children"],
        tags=[],
        created_at=now,
        updated_at=now,
        created_by="test",
        approved_by=None,
    )
    body = RuleBody(
        basic_policy="食事前にお菓子を与えない",
        applicable_conditions="子ども全員",
        exception_conditions="体調不良の場合",
        decision_criteria="夕食前かどうか",
    )
    result = rule_repository.create_rule_with_new_id(
        conn,
        rules_root=rules_root,
        front_matter=front_matter,
        body=body,
        change_reason="test",
    )
    conn.execute("UPDATE rules SET status = 'active' WHERE id = ?", (result.rule_id,))
    conn.commit()
    return result.rule_id


def _context(db_path: Path, rules_root: Path, recorder: TurnJudgmentRecorder):
    ctx = AgentRuleContext(
        conversation_id="conversation-1",
        db_path=db_path,
        rules_root=rules_root,
        broker=PermissionBroker(timeout_seconds=1),
        audit=AuditTrail(),
        judgment_recorder=recorder,
        turn_key="turn-1",
    )
    ctx.bind_session("session-1")
    return {tool.name: tool for tool in build_agent_rule_tools(ctx)}


def test_store_writes_header_with_versions(db_fixture) -> None:
    db_path, _, _ = db_fixture
    store = JudgmentLogStore(db_path)
    log_id = store.record(
        conversation_id="conversation-1",
        message_id=None,
        applied_rules=[{"rule_id": "r-1", "version": 2, "source": "search_hit"}],
        provider="ollama",
        model="gemma4:e2b",
    )
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM judgment_logs WHERE id = ?", (log_id,)
        ).fetchone()
    assert row["conversation_id"] == "conversation-1"
    assert row["message_id"] is None
    assert row["provider"] == "ollama"
    assert row["model"] == "gemma4:e2b"
    applied = json.loads(row["applied_rules_json"])
    assert applied == [{"rule_id": "r-1", "version": 2, "source": "search_hit"}]
    assert row["created_at"].endswith("+00:00")


def test_recorder_dedupes_and_rebinds_turn() -> None:
    recorder = TurnJudgmentRecorder()
    recorder.record(
        "turn-1",
        conversation_id="conversation-1",
        rule_id="r-1",
        version=1,
        source="search_hit",
        tool_name="search_rules",
    )
    recorder.record(
        "turn-1",
        conversation_id="conversation-1",
        rule_id="r-1",
        version=1,
        source="get_rule",
        tool_name="get_rule",
    )
    recorder.record(
        "turn-1",
        conversation_id="conversation-1",
        rule_id="r-1",
        version=2,
        source="evaluate_related",
        tool_name="evaluate_rule",
    )
    recorder.rebind_turn(None, "session-1")
    recorder.rebind_turn("turn-1", "session-1")
    taken = recorder.take("session-1")
    assert [(item["rule_id"], item["version"]) for item in taken] == [
        ("r-1", 1),
        ("r-1", 2),
    ]
    assert taken[0]["source"] == "search_hit"
    assert recorder.take("session-1") == []


def test_tools_record_applied_rules(db_fixture) -> None:
    db_path, rules_root, conn = db_fixture
    rule_id = _seed_rule(conn, rules_root, "お菓子の与え方")
    recorder = TurnJudgmentRecorder()
    tools = _context(db_path, rules_root, recorder)

    tools["search_rules"].handler("search_rules", {"query": "お菓子"})
    tools["get_rule"].handler("get_rule", {"rule_id": rule_id})
    tools["evaluate_rule"].handler(
        "evaluate_rule",
        {
            "rule_candidate": {
                "title": "夕食を残した場合のデザート",
                "content": "夕食を残した場合はデザートを与えない",
            }
        },
    )

    applied = recorder.take("turn-1")
    # (rule_id, version) 単位で dedup するので source は最初の search_hit が残る
    assert {(item["rule_id"], item["version"], item["source"]) for item in applied} == {
        (rule_id, 1, "search_hit"),
    }


def test_finalize_writes_single_judgment_log(db_fixture) -> None:
    db_path, _, _ = db_fixture
    settings = Settings(model="gemma4:e2b", provider="ollama", database_path=db_path)
    service = ChatService(
        settings=settings,
        judgment_logs=JudgmentLogStore(db_path),
    )
    service._turn_judgments.record(
        "turn-9",
        conversation_id="conversation-1",
        rule_id="r-1",
        version=3,
        source="search_hit",
        tool_name="search_rules",
    )
    assert (
        service.finalize_turn_judgment(
            "conversation-1",
            "turn-9",
            message_id="message-9",
            model="gemma4:e2b",
        )
        is not None
    )
    # 2 回目の finalize は空なので行を増やさない
    assert (
        service.finalize_turn_judgment("conversation-1", "turn-9", model=None) is None
    )

    thread = Thread(
        thread_id="conversation-1",
        session_id="session-1",
        title="t",
        created_at=tokyo_now().isoformat(),
        closed_at=None,
        model="gemma4:e2b",
    )
    service._turn_judgments.record(
        "frame-turn",
        conversation_id="conversation-1",
        rule_id="r-2",
        version=1,
        source="get_rule",
        tool_name="get_rule",
    )
    frame = service._publish_monitor(
        thread,
        "run_finished",
        {"message_id": "message-10"},
        turn_id="frame-turn",
    )
    assert frame["event_type"] == "run_finished"

    with connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM judgment_logs ORDER BY id").fetchall()
    assert len(rows) == 2
    assert json.loads(rows[1]["applied_rules_json"])[0]["rule_id"] == "r-2"
    assert rows[1]["message_id"] == "message-10"
    assert rows[1]["provider"] == "ollama"
    assert rows[1]["model"] == "gemma4:e2b"
