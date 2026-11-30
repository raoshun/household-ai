"use client";

/**
 * `/history` 履歴画面 (Phase 4 決定 4.6): タブ 2 つの単一画面。
 *
 * - 判断履歴タブ: `GET /api/history/judgment-logs` の一覧 (作成時刻・provider・
 *   model・適用ルール) と行クリックの詳細 (`applied_rules` を整形表示)。
 * - 監査ログタブ: `GET /api/audit` の一覧 (時刻・actor・kind・action・target) と
 *   kind / actor フィルター、limit/offset ページング。
 *
 * 時刻は既存 `DateTime` (JST +09:00) を使う。判定済みの backend は新しい順
 * (id DESC) で返すため、ページは「新しい順 N 件目から」でめくる。
 */
import Link from "next/link";
import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { DateTime } from "@/components/DateTime";
import type { AuditLogEntryDto, JudgmentLogRowDto } from "@/lib/types";
import { describeError, defaultHistoryRuntime, type HistoryRuntime } from "./runtime";
import styles from "./history.module.css";

export interface HistoryScreenProps {
  runtime?: Partial<HistoryRuntime>;
}

const PAGE_SIZE = 20;

/** backend の監査 kind (audit_logs.resource_type) の既知一覧。絞り込み select 用。 */
const AUDIT_KINDS = [
  "approval",
  "rule_approval_request",
  "rule_deletion",
  "rule_mutation",
  "rule_update",
  "session",
] as const;

type TabKey = "judgment" | "audit";

// 既定 runtime は共有の不変オブジェクト (RulesScreen と同じ回帰対策)。
const EMPTY_RUNTIME: Partial<HistoryRuntime> = {};

interface PageState<T> {
  rows: T[];
  total: number;
  errorText: string | null;
}

export default function HistoryScreen({ runtime = EMPTY_RUNTIME }: HistoryScreenProps) {
  const resolved = useMemo<HistoryRuntime>(
    () => ({ ...defaultHistoryRuntime, ...runtime }),
    [runtime],
  );
  const [tab, setTab] = useState<TabKey>("judgment");

  return (
    <main className={styles.screen}>
      <header className={styles.header}>
        <h1 className={styles.title}>履歴</h1>
        <div className={styles.headerActions}>
          <Link className="g-btn g-btn--sm g-btn--outlined" href="/">
            チャットへ戻る
          </Link>
        </div>
      </header>

      <div className={styles.tabs} role="tablist" aria-label="履歴の種類">
        <button
          type="button"
          role="tab"
          id="tab-judgment"
          aria-selected={tab === "judgment"}
          aria-controls="panel-judgment"
          className={styles.tab}
          onClick={() => setTab("judgment")}
        >
          判断履歴
        </button>
        <button
          type="button"
          role="tab"
          id="tab-audit"
          aria-selected={tab === "audit"}
          aria-controls="panel-audit"
          className={styles.tab}
          onClick={() => setTab("audit")}
        >
          監査ログ
        </button>
      </div>

      {tab === "judgment" ? (
        <div role="tabpanel" id="panel-judgment" aria-labelledby="tab-judgment">
          <JudgmentPanel resolved={resolved} />
        </div>
      ) : (
        <div role="tabpanel" id="panel-audit" aria-labelledby="tab-audit">
          <AuditPanel resolved={resolved} />
        </div>
      )}
    </main>
  );
}

/* ------------------------------------------------------------------ 判断履歴 */

function JudgmentPanel({ resolved }: { resolved: HistoryRuntime }) {
  const [offset, setOffset] = useState(0);
  const [state, setState] = useState<PageState<JudgmentLogRowDto> | null>(null);
  const [selected, setSelected] = useState<JudgmentLogRowDto | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    resolved
      .fetchJudgmentLogs({ limit: PAGE_SIZE, offset, signal: controller.signal })
      .then(
        (page) => setState({ rows: page.logs, total: page.total, errorText: null }),
        (error: unknown) => setState({ rows: [], total: 0, errorText: describeError(error) }),
      );
    return () => controller.abort();
  }, [resolved, offset]);

  const rows = state?.rows ?? [];
  const total = state?.total ?? 0;

  return (
    <>
      {state?.errorText ? (
        <p className={styles.error} role="alert">
          {state.errorText}
        </p>
      ) : null}
      {state && rows.length === 0 && !state.errorText ? (
        <p className={styles.empty}>判断履歴はまだありません。</p>
      ) : null}
      {rows.length > 0 ? (
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th scope="col">作成時刻</th>
                <th scope="col">provider</th>
                <th scope="col">model</th>
                <th scope="col">適用ルール</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr
                  key={row.id}
                  role="button"
                  tabIndex={0}
                  aria-label={`判断履歴 ${row.id} の詳細`}
                  className={`${styles.rowClickable} ${
                    selected?.id === row.id ? styles.rowSelected : ""
                  }`}
                  onClick={() => setSelected(row)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" || event.key === " ") {
                      event.preventDefault();
                      setSelected(row);
                    }
                  }}
                >
                  <td>
                    <DateTime value={row.createdAt} />
                  </td>
                  <td>{row.provider ?? "—"}</td>
                  <td>{row.model ?? "—"}</td>
                  <td className={styles.wrapCell}>{formatAppliedRules(row)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      <Pager
        offset={offset}
        pageSize={PAGE_SIZE}
        total={total}
        onOffsetChange={(next) => {
          setSelected(null);
          setOffset(next);
        }}
      />
      {selected ? <JudgmentDetail row={selected} /> : null}
    </>
  );
}

function formatAppliedRules(row: JudgmentLogRowDto): string {
  if (row.appliedRules.length === 0) {
    return "—";
  }
  return row.appliedRules
    .map((rule) => `${rule.ruleId} v${rule.version ?? "?"}`)
    .join(", ");
}

function JudgmentDetail({ row }: { row: JudgmentLogRowDto }) {
  return (
    <section className={styles.detail} aria-label="判断履歴の詳細">
      <h2 className={styles.detailTitle}>判断 #{row.id} の適用ルール</h2>
      <p className={styles.detailMeta}>
        <span>会話: {row.conversationId}</span>
        <span>message: {row.messageId ?? "—"}</span>
        <span>
          作成時刻: <DateTime value={row.createdAt} />
        </span>
        <span>provider: {row.provider ?? "—"}</span>
        <span>model: {row.model ?? "—"}</span>
      </p>
      {row.appliedRules.length === 0 ? (
        <p className={styles.empty}>このターンで適用されたルールはありません。</p>
      ) : (
        <ul className={styles.ruleList}>
          {row.appliedRules.map((rule, index) => (
            <li className={styles.ruleItem} key={`${rule.ruleId}-${rule.version}-${index}`}>
              <span>ルール: {rule.ruleId}</span>
              <span>version: {rule.version ?? "?"}</span>
              <span>出どころ: {rule.source ?? "—"}</span>
              <span>tool: {rule.toolName ?? "—"}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/* -------------------------------------------------------------------- 監査ログ */

function AuditPanel({ resolved }: { resolved: HistoryRuntime }) {
  const [offset, setOffset] = useState(0);
  const [kind, setKind] = useState("");
  const [actorInput, setActorInput] = useState("");
  const [actor, setActor] = useState("");
  const [state, setState] = useState<PageState<AuditLogEntryDto> | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    resolved
      .fetchAuditLogs({
        kind: kind === "" ? undefined : kind,
        actor: actor === "" ? undefined : actor,
        limit: PAGE_SIZE,
        offset,
        signal: controller.signal,
      })
      .then(
        (page) => setState({ rows: page.entries, total: page.total, errorText: null }),
        (error: unknown) => setState({ rows: [], total: 0, errorText: describeError(error) }),
      );
    return () => controller.abort();
  }, [resolved, kind, actor, offset]);

  const handleActorSubmit = useCallback(
    (event: FormEvent<HTMLFormElement>) => {
      event.preventDefault();
      setOffset(0);
      setActor(actorInput.trim());
    },
    [actorInput],
  );

  const rows = state?.rows ?? [];
  const total = state?.total ?? 0;

  return (
    <>
      <form className={styles.toolbar} onSubmit={handleActorSubmit} role="search">
        <label htmlFor="audit-kind">kind</label>
        <select
          id="audit-kind"
          className="g-text-field"
          value={kind}
          onChange={(event) => {
            setOffset(0);
            setKind(event.target.value);
          }}
        >
          <option value="">すべて</option>
          {AUDIT_KINDS.map((value) => (
            <option key={value} value={value}>
              {value}
            </option>
          ))}
        </select>
        <label htmlFor="audit-actor">actor</label>
        <input
          id="audit-actor"
          className="g-text-field"
          type="search"
          placeholder="actor (例: family)"
          value={actorInput}
          onChange={(event) => setActorInput(event.target.value)}
        />
        <button className="g-btn g-btn--sm" type="submit">
          絞り込む
        </button>
        {kind !== "" || actor !== "" ? (
          <button
            className="g-btn g-btn--sm g-btn--outlined"
            type="button"
            onClick={() => {
              setOffset(0);
              setKind("");
              setActorInput("");
              setActor("");
            }}
          >
            解除
          </button>
        ) : null}
      </form>

      {state?.errorText ? (
        <p className={styles.error} role="alert">
          {state.errorText}
        </p>
      ) : null}
      {state && rows.length === 0 && !state.errorText ? (
        <p className={styles.empty}>監査ログはまだありません。</p>
      ) : null}
      {rows.length > 0 ? (
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th scope="col">時刻</th>
                <th scope="col">actor</th>
                <th scope="col">kind</th>
                <th scope="col">action</th>
                <th scope="col">target</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.id}>
                  <td>
                    <DateTime value={row.createdAt} />
                  </td>
                  <td>{row.actor}</td>
                  <td>{row.kind}</td>
                  <td>{row.action}</td>
                  <td className={styles.wrapCell} title={JSON.stringify(row.details)}>
                    {row.target ?? "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      <Pager offset={offset} pageSize={PAGE_SIZE} total={total} onOffsetChange={setOffset} />
    </>
  );
}

/* ---------------------------------------------------------------------- pager */

function Pager({
  offset,
  pageSize,
  total,
  onOffsetChange,
}: {
  offset: number;
  pageSize: number;
  total: number;
  onOffsetChange: (next: number) => void;
}) {
  if (total <= pageSize && offset === 0) {
    return null;
  }
  const last = Math.min(offset + pageSize, total);
  return (
    <nav className={styles.pager} aria-label="ページ移動">
      <button
        className="g-btn g-btn--sm g-btn--outlined"
        type="button"
        disabled={offset === 0}
        onClick={() => onOffsetChange(Math.max(0, offset - pageSize))}
      >
        新しい方へ
      </button>
      <span className={styles.pagerInfo}>
        {total === 0 ? "0" : `${offset + 1}〜${last} 件目 / 全 ${total} 件`}
      </span>
      <button
        className="g-btn g-btn--sm g-btn--outlined"
        type="button"
        disabled={offset + pageSize >= total}
        onClick={() => onOffsetChange(offset + pageSize)}
      >
        古い方へ
      </button>
    </nav>
  );
}
