"use client";

/**
 * ルール一覧・検索 (`GET /api/rules` / `GET /api/rules/search`)。
 *
 * 検索語が-empty なら一覧、入力中は検索。検索は backend が active のみ返す
 * (contract §3: active 限定検索)。行から詳細 `/rules/[id]` へ。
 */
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { StatusBadge } from "@/components/StatusBadge";
import { ruleCategoryLabelJa } from "@/lib/status";
import type { RuleSearchHitDto, RuleSummaryDto } from "@/lib/types";
import { describeError, defaultRulesRuntime, type RulesRuntime } from "./runtime";
import styles from "./rules.module.css";

export interface RulesScreenProps {
  runtime?: Partial<RulesRuntime>;
}

interface ListState {
  rules: RuleSummaryDto[];
  errorText: string | null;
}

interface SearchState {
  hits: RuleSearchHitDto[];
  errorText: string | null;
}

// デフォルトの runtime は共有の不変オブジェクト (毎レンダー新規リテラルだと
// resolved が不安定になりロード effect が無限再走する)。
const EMPTY_RUNTIME: Partial<RulesRuntime> = {};

export default function RulesScreen({ runtime = EMPTY_RUNTIME }: RulesScreenProps) {
  const resolved = useMemo<RulesRuntime>(() => ({ ...defaultRulesRuntime, ...runtime }), [runtime]);
  const [list, setList] = useState<ListState | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [submitQuery, setSubmitQuery] = useState("");
  const [search, setSearch] = useState<SearchState | null>(null);
  const requestSeq = useRef(0);

  useEffect(() => {
    const controller = new AbortController();
    const seq = requestSeq.current + 1;
    requestSeq.current = seq;
    resolved.fetchRules({ signal: controller.signal }).then(
      (rules) => {
        if (requestSeq.current === seq) setList({ rules, errorText: null });
      },
      (error: unknown) => {
        if (requestSeq.current !== seq) return;
        setList({ rules: [], errorText: describeError(error) });
      },
    );
    return () => controller.abort();
  }, [resolved]);

  useEffect(() => {
    if (submitQuery === "") {
      setSearch(null);
      return;
    }
    const controller = new AbortController();
    const seq = requestSeq.current + 1;
    requestSeq.current = seq;
    resolved.searchRules({ q: submitQuery, signal: controller.signal }).then(
      (hits) => {
        if (requestSeq.current === seq) setSearch({ hits, errorText: null });
      },
      (error: unknown) => {
        if (requestSeq.current !== seq) return;
        setSearch({ hits: [], errorText: describeError(error) });
      },
    );
    return () => controller.abort();
  }, [resolved, submitQuery]);

  const handleSubmit = useCallback(
    (event: FormEvent<HTMLFormElement>) => {
      event.preventDefault();
      setSubmitQuery(searchQuery.trim());
    },
    [searchQuery],
  );

  const searching = submitQuery !== "";
  const state = searching ? search : list;
  const errorText = state?.errorText ?? null;

  return (
    <main className={styles.screen}>
      <header className={styles.header}>
        <h1 className={styles.title}>ルール管理</h1>
        <div className={styles.headerActions}>
          <Link className="g-btn g-btn--sm" href="/rules/new">
            新規作成
          </Link>
          <Link className="g-btn g-btn--sm g-btn--outlined" href="/">
            チャットへ戻る
          </Link>
        </div>
      </header>

      <form className={styles.searchForm} onSubmit={handleSubmit} role="search">
        <input
          className="g-text-field"
          type="search"
          placeholder="キーワードで検索 (active のみ)"
          aria-label="ルール検索"
          value={searchQuery}
          onChange={(event) => setSearchQuery(event.target.value)}
        />
        <button className="g-btn g-btn--sm" type="submit">
          検索
        </button>
        {searching ? (
          <button className="g-btn g-btn--sm g-btn--outlined" type="button" onClick={() => {
            setSearchQuery("");
            setSubmitQuery("");
          }}>
            一覧に戻す
          </button>
        ) : null}
      </form>

      {errorText ? (
        <div className="g-banner g-banner--critical" role="alert">
          <span className="g-banner__title">読み込みに失敗しました</span>
          <p className="g-banner__description">{errorText}</p>
        </div>
      ) : null}

      {state === null ? (
        <div className="g-skeleton" style={{ height: "12rem" }} />
      ) : (
        <ul className={styles.list} aria-label="ルール一覧">
          {searching
            ? (search?.hits ?? []).map((hit) => (
                <li className={styles.listItem} key={hit.ruleId}>
                  <RuleRow
                    ruleId={hit.ruleId}
                    title={hit.title}
                    category={hit.category}
                    status={hit.status}
                    version={hit.version}
                    updatedAt={null}
                    summary={hit.summary}
                  />
                </li>
              ))
            : (list?.rules ?? []).map((rule) => (
                <li className={styles.listItem} key={rule.ruleId}>
                  <RuleRow
                    ruleId={rule.ruleId}
                    title={rule.title}
                    category={rule.category}
                    status={rule.status}
                    version={rule.version}
                    updatedAt={rule.updatedAt}
                    summary={null}
                  />
                </li>
              ))}
          {searching && (search?.hits.length ?? 0) === 0 ? (
            <li className={styles.empty}>該当するルールはありません。</li>
          ) : null}
          {!searching && (list?.rules.length ?? 1) === 0 ? (
            <li className={styles.empty}>ルールはまだありません。</li>
          ) : null}
        </ul>
      )}
    </main>
  );
}

function RuleRow({
  ruleId,
  title,
  category,
  status,
  version,
  updatedAt,
  summary,
}: {
  ruleId: string;
  title: string;
  category: string;
  status: string;
  version: number;
  updatedAt: string | null;
  summary: string | null;
}) {
  return (
    <Link className={styles.ruleLink} href={`/rules/${ruleId}`}>
      <span className={styles.ruleTitle}>{title}</span>
      <span className={styles.ruleMeta}>
        <code className="g-code-chip">{ruleId}</code>
        <span>{ruleCategoryLabelJa(category)}</span>
        <StatusBadge status={status} />
        <span>v{version}</span>
        {updatedAt ? <time dateTime={updatedAt}>{formatDateTime(updatedAt)}</time> : null}
      </span>
      {summary ? <span className={styles.ruleSummary}>{summary}</span> : null}
    </Link>
  );
}

function formatDateTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("ja-JP", { timeZone: "Asia/Tokyo" });
}
