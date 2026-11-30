"use client";

/**
 * 承認画面 (contract §3 / Phase 3 完了条件 (3))。
 *
 * 2 面構成:
 *  (a) HITL 承認: `GET /api/approvals?status=pending` を cards + list で表示し、
 *      1 件ずつ `POST /api/approvals/{id}/approve|reject` {feedback?}、
 *      まとめて `POST /api/approvals/resolve-pending` {approved} で裁く。
 *  (b) rule 版承認待ち: `GET /api/rules?status=pending_approval` を list で表示し、
 *      `POST /api/rules/{id}/approve|reject` {review_comment?} で裁く。
 * decided_by・permission_source を表示契约 (UI契約 §5 / f398d81 系 tests)。
 */
import Link from "next/link";
import {
  useCallback,
  useEffect,
  useMemo,
  useState,
  type ChangeEvent,
  type FormEvent,
} from "react";
import { StatusBadge } from "@/components/StatusBadge";
import {
  decidedByLabelJa,
  permissionSourceLabelJa,
  ruleCategoryLabelJa,
} from "@/lib/status";
import type { ApprovalRecord, RuleSummaryDto } from "@/lib/types";
import defaultApprovalsRuntime, { type ApprovalsRuntime } from "./runtime";
import { describeError } from "../chat/runtime";
import styles from "./approvals.module.css";

export interface ApprovalsScreenProps {
  runtime?: Partial<ApprovalsRuntime>;
}

/** 解決操作には approval_id が必須なので、null を持たない型に絞る。 */
type ResolvableApproval = ApprovalRecord & { approval_id: string };

function isResolvable(approval: ApprovalRecord): approval is ResolvableApproval {
  return approval.approval_id !== null;
}

function toResolvable(approvals: ApprovalRecord[]): ResolvableApproval[] {
  return approvals.filter(isResolvable);
}

interface ApprovalsPlaneState {
  approvals: ResolvableApproval[];
  errorText: string | null;
}

interface RulesPlaneState {
  rules: RuleSummaryDto[];
  errorText: string | null;
}

function formatArguments(args: Record<string, unknown> | null): string {
  if (!args || Object.keys(args).length === 0) return "(引数なし)";
  try {
    return JSON.stringify(args, null, 2);
  } catch {
    return String(args);
  }
}

// デフォルトの runtime は共有の不変オブジェクト (毎レンダー新規リテラルだと
// resolved が不安定になりロード effect が無限再走する)。
const EMPTY_RUNTIME: Partial<ApprovalsRuntime> = {}

export default function ApprovalsScreen({ runtime = EMPTY_RUNTIME }: ApprovalsScreenProps) {
  const resolved = useMemo<ApprovalsRuntime>(
    () => ({ ...defaultApprovalsRuntime, ...runtime }),
    [runtime],
  );
  const [plane, setPlane] = useState<ApprovalsPlaneState | null>(null);
  const [rules, setRules] = useState<RulesPlaneState | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [pendingKey, setPendingKey] = useState<string | null>(null);
  const [feedbacks, setFeedbacks] = useState<Record<string, string>>({});

  const loadAll = useCallback(() => {
    resolved.listApprovals("pending").then(
      (approvals) => setPlane({ approvals: toResolvable(approvals), errorText: null }),
      (error: unknown) => setPlane({ approvals: [], errorText: describeError(error) }),
    );
    resolved.listPendingRules().then(
      (items) => setRules({ rules: items, errorText: null }),
      (error: unknown) => setRules({ rules: [], errorText: describeError(error) }),
    );
  }, [resolved]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const runAction = useCallback(
    async (key: string, fn: () => Promise<unknown>) => {
      setPendingKey(key);
      setActionError(null);
      try {
        await fn();
        loadAll();
      } catch (error) {
        setActionError(describeError(error));
      } finally {
        setPendingKey(null);
      }
    },
    [loadAll],
  );

  const resolveHitl = (approval: ResolvableApproval, approved: boolean) =>
    runAction(`hitl:${approval.approval_id}`, () =>
      resolved.resolveApproval(
        approval.approval_id,
        approved,
        feedbacks[approval.approval_id]?.trim() || undefined,
      ),
    );

  const resolveBulk = (approved: boolean) =>
    runAction("hitl:bulk", () => resolved.resolvePendingApprovals(approved));

  const reviewRule = (rule: RuleSummaryDto, approved: boolean) =>
    runAction(`rule:${rule.ruleId}`, () => {
      const comment = feedbacks[`rule:${rule.ruleId}`]?.trim() || undefined;
      return approved
        ? resolved.approveRule(rule.ruleId, comment)
        : resolved.rejectRule(rule.ruleId, comment);
    });

  const onFeedbackChange = (key: string) => (event: ChangeEvent<HTMLInputElement>) => {
    const value = event.target.value;
    setFeedbacks((prev) => ({ ...prev, [key]: value }));
  };

  const preventDefault = (event: FormEvent) => event.preventDefault();

  const approvalsError = plane?.errorText ?? rules?.errorText ?? null;
  const busy = pendingKey !== null;

  return (
    <main className={styles.screen}>
      <header className={styles.header}>
        <h1 className={styles.title}>承認</h1>
        <div className={styles.headerActions}>
          <Link href="/">チャットへ戻る</Link>
          <button type="button" onClick={loadAll}>
            再読込
          </button>
        </div>
      </header>

      {approvalsError ? (
        <p className={styles.banner} role="alert">
          承認の取得に失敗しました: {approvalsError}
        </p>
      ) : null}
      {actionError ? (
        <p className={styles.banner} role="alert">
          操作に失敗しました: {actionError}
        </p>
      ) : null}

      <section className={styles.section} aria-label="HITL 承認">
        <h2 className={styles.sectionTitle}>
          実行承認 (AI のツール実行)
          {plane && plane.approvals.length > 0 ? (
            <span>
              <StatusBadge status="pending" label={`${plane.approvals.length} 件`} />
            </span>
          ) : null}
        </h2>
        {plane?.approvals.length ? (
          <>
            <ul className={styles.cards}>
              {plane.approvals.map((approval) => {
                const key = `hitl:${approval.approval_id}`;
                return (
                  <li className={styles.card} key={approval.approval_id}>
                    <div className={styles.cardHeading}>
                      <span>{approval.tool_name}</span>
                      <StatusBadge status={approval.status} />
                    </div>
                    <dl className={styles.metaGrid}>
                      <div>
                        <dt>決定者</dt>
                        <dd>{decidedByLabelJa(approval.decided_by)}</dd>
                      </div>
                      <div>
                        <dt>判断根拠</dt>
                        <dd>{permissionSourceLabelJa(approval.permission_source)}</dd>
                      </div>
                      <div>
                        <dt>セッション</dt>
                        <dd>{approval.session_id}</dd>
                      </div>
                      <div>
                        <dt>作成日時</dt>
                        <dd>{approval.created_at ?? "—"}</dd>
                      </div>
                    </dl>
                    {approval.reason ? <p>{approval.reason}</p> : null}
                    <pre className={styles.arguments}>{formatArguments(approval.arguments)}</pre>
                    <form className={styles.decisionRow} onSubmit={preventDefault}>
                      <input
                        aria-label={`フィードバック (${approval.tool_name})`}
                        className={styles.feedbackInput}
                        placeholder="フィードバック (任意)"
                        value={feedbacks[approval.approval_id] ?? ""}
                        onChange={onFeedbackChange(approval.approval_id)}
                      />
                      <button
                        type="button"
                        className={styles.approveButton}
                        disabled={busy}
                        onClick={() => resolveHitl(approval, true)}
                      >
                        承認
                      </button>
                      <button
                        type="button"
                        className={styles.rejectButton}
                        disabled={busy}
                        onClick={() => resolveHitl(approval, false)}
                      >
                        却下
                      </button>
                    </form>
                  </li>
                );
              })}
            </ul>
            <form className={styles.decisionRow} onSubmit={preventDefault}>
              <button
                type="button"
                className={styles.approveButton}
                disabled={busy}
                onClick={() => resolveBulk(true)}
              >
                すべて承認
              </button>
              <button
                type="button"
                className={styles.rejectButton}
                disabled={busy}
                onClick={() => resolveBulk(false)}
              >
                すべて却下
              </button>
            </form>
          </>
        ) : (
          <p className={styles.notice}>
            {plane ? "実行待ちの承認はありません。" : "読み込み中…"}
          </p>
        )}
      </section>

      <section className={styles.section} aria-label="ルール版承認待ち">
        <h2 className={styles.sectionTitle}>
          ルール変更の承認
          {rules && rules.rules.length > 0 ? (
            <span>
              <StatusBadge status="pending_approval" label={`${rules.rules.length} 件`} />
            </span>
          ) : null}
        </h2>
        {rules?.rules.length ? (
          <ul className={styles.cards}>
            {rules.rules.map((rule) => {
              const key = `rule:${rule.ruleId}`;
              return (
                <li className={styles.card} key={rule.ruleId}>
                  <div className={styles.cardHeading}>
                    <Link className={styles.link} href={`/rules/${rule.ruleId}`}>
                      {rule.title}
                    </Link>
                    <span>
                      <StatusBadge status={rule.status} /> v{rule.version}
                    </span>
                  </div>
                  <dl className={styles.metaGrid}>
                    <div>
                      <dt>カテゴリ</dt>
                      <dd>{ruleCategoryLabelJa(rule.category)}</dd>
                    </div>
                    <div>
                      <dt>優先度</dt>
                      <dd>{rule.priority}</dd>
                    </div>
                  </dl>
                  <form className={styles.decisionRow} onSubmit={preventDefault}>
                    <input
                      aria-label={`レビューコメント (${rule.title})`}
                      className={styles.feedbackInput}
                      placeholder="レビューコメント (任意)"
                      value={feedbacks[key] ?? ""}
                      onChange={onFeedbackChange(key)}
                    />
                    <button
                      type="button"
                      className={styles.approveButton}
                      disabled={busy}
                      onClick={() => reviewRule(rule, true)}
                    >
                      承認
                    </button>
                    <button
                      type="button"
                      className={styles.rejectButton}
                      disabled={busy}
                      onClick={() => reviewRule(rule, false)}
                    >
                      却下
                    </button>
                  </form>
                </li>
              );
            })}
          </ul>
        ) : (
          <p className={styles.notice}>
            {rules ? "承認待ちのルール変更はありません。" : "読み込み中…"}
          </p>
        )}
      </section>
    </main>
  );
}
