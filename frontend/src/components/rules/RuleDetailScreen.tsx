"use client";

/**
 * ルール詳細 (`GET /api/rules/{id}`)。
 *
 * front matter の主要属性 + 本文 4 節 + バージョン一覧を表示する。
 * backend は過去 version の本文 text を API で返さないため、「前後 text 並記の
 * 差分表示」は編集画面 (`/rules/[id]/edit`) 側で実装している。
 */
import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";
import { StatusBadge } from "@/components/StatusBadge";
import { ruleCategoryLabelJa, ruleTypeLabelJa } from "@/lib/status";
import type { RuleDetailDto, RuleVersionDto } from "@/lib/types";
import { RULE_BODY_SECTIONS } from "./markdown";
import { describeError, defaultRulesRuntime, type RulesRuntime } from "./runtime";
import styles from "./rules.module.css";

export interface RuleDetailScreenProps {
  ruleId: string;
  runtime?: Partial<RulesRuntime>;
}

interface DetailState {
  detail: RuleDetailDto | null;
  versions: RuleVersionDto[];
  errorText: string | null;
}

// デフォルトの runtime は共有の不変オブジェクト (毎レンダー新規リテラルだと
// resolved が不安定になりロード effect が無限再走する)。
const EMPTY_RUNTIME: Partial<RulesRuntime> = {}

export default function RuleDetailScreen({
  ruleId,
  runtime = EMPTY_RUNTIME,
}: RuleDetailScreenProps) {
  const resolved = useMemo<RulesRuntime>(() => ({ ...defaultRulesRuntime, ...runtime }), [runtime]);
  const [state, setState] = useState<DetailState | null>(null);
  const requestSeq = useRef(0);

  useEffect(() => {
    const controller = new AbortController();
    const seq = requestSeq.current + 1;
    requestSeq.current = seq;
    let cancelled = false;
    Promise.all([
      resolved.fetchRuleDetail(ruleId, controller.signal),
      resolved.fetchRuleVersions(ruleId, controller.signal).catch(() => [] as RuleVersionDto[]),
    ]).then(
      ([detail, versions]) => {
        if (!cancelled) setState({ detail, versions, errorText: null });
      },
      (error: unknown) => {
        if (cancelled) return;
        setState({ detail: null, versions: [], errorText: describeError(error) });
      },
    );
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [resolved, ruleId]);

  if (state === null) {
    return (
      <main className={styles.screen}>
        <div className="g-skeleton" style={{ height: "20rem" }} />
      </main>
    );
  }

  if (state.errorText || !state.detail) {
    return (
      <main className={styles.screen}>
        <BackLink />
        <div className="g-banner g-banner--critical" role="alert">
          <span className="g-banner__title">ルールを読み込めません</span>
          <p className="g-banner__description">{state.errorText ?? "不明なエラー"}</p>
        </div>
      </main>
    );
  }

  const detail = state.detail;

  return (
    <main className={styles.screen}>
      <header className={styles.header}>
        <h1 className={styles.title}>{detail.title}</h1>
        <div className={styles.headerActions}>
          <Link className="g-btn g-btn--sm" href={`/rules/${detail.ruleId}/edit`}>
            編集
          </Link>
          <Link className="g-btn g-btn--sm g-btn--outlined" href="/rules">
            一覧へ戻る
          </Link>
        </div>
      </header>

      <dl className={styles.metaGrid}>
        <div>
          <dt>ID</dt>
          <dd>
            <code className="g-code-chip">{detail.ruleId}</code>
          </dd>
        </div>
        <div>
          <dt>状態</dt>
          <dd>
            <StatusBadge status={detail.status} />
          </dd>
        </div>
        <div>
          <dt>カテゴリ</dt>
          <dd>{ruleCategoryLabelJa(detail.category)}</dd>
        </div>
        <div>
          <dt>種別</dt>
          <dd>{ruleTypeLabelJa(detail.ruleType)}</dd>
        </div>
        <div>
          <dt>優先度</dt>
          <dd>{detail.priority}</dd>
        </div>
        <div>
          <dt>適用対象</dt>
          <dd>{detail.applicableTo.length > 0 ? detail.applicableTo.join(", ") : "指定なし"}</dd>
        </div>
        <div>
          <dt>タグ</dt>
          <dd>{detail.tags.length > 0 ? detail.tags.join(", ") : "指定なし"}</dd>
        </div>
        <div>
          <dt>現在 version</dt>
          <dd>{detail.currentVersion}</dd>
        </div>
        <div>
          <dt>作成者</dt>
          <dd>{detail.createdBy ?? "不明"}</dd>
        </div>
        <div>
          <dt>最終承認者</dt>
          <dd>{detail.approvedBy ?? "未承認"}</dd>
        </div>
        <div>
          <dt>最終更新</dt>
          <dd>{detail.updatedAt ? formatDateTime(detail.updatedAt) : "不明"}</dd>
        </div>
      </dl>

      <section className={styles.bodySections} aria-label="ルール本文">
        {RULE_BODY_SECTIONS.map(({ key, heading }) => (
          <div className={styles.section} key={key}>
            <h2>{heading}</h2>
            <p className={styles.sectionText}>{detail.body[key]}</p>
          </div>
        ))}
      </section>

      <section aria-label="バージョン一覧">
        <h2 className={styles.sectionHeading}>バージョン一覧</h2>
        {state.versions.length === 0 ? (
          <p className={styles.empty}>バージョン情報が取得できませんでした。</p>
        ) : (
          <table className={styles.versionTable}>
            <thead>
              <tr>
                <th>version</th>
                <th>要約</th>
                <th>変更理由</th>
                <th>作成者</th>
                <th>承認者</th>
                <th>作成日時</th>
              </tr>
            </thead>
            <tbody>
              {state.versions.map((version) => (
                <tr key={version.version}>
                  <td>
                    {version.version === detail.currentVersion ? (
                      <strong>v{version.version}</strong>
                    ) : (
                      `v${version.version}`
                    )}
                  </td>
                  <td>{version.summary ?? "-"}</td>
                  <td>{version.changeReason ?? "-"}</td>
                  <td>{version.createdBy ?? "-"}</td>
                  <td>{version.approvedBy ?? "-"}</td>
                  <td>{version.createdAt ? formatDateTime(version.createdAt) : "-"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <p className={styles.note}>
          過去 version の本文是比较できません (backend が現在の本文のみ返す)。
          差分は編集画面で表示します。
        </p>
      </section>
    </main>
  );
}

function BackLink() {
  return (
    <p>
      <Link href="/rules">ルール一覧へ戻る</Link>
    </p>
  );
}

function formatDateTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("ja-JP", { timeZone: "Asia/Tokyo" });
}
