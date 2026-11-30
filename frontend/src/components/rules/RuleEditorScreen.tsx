"use client";

/**
 * ルール新規作成 / 編集 (`POST/PUT /api/rules`)。
 *
 * contract §3 の「新規・編集画面 + 前後 text 並記の差分表示」を、編集時は
 * 読み込んだ現在の Markdown と編集中 draft の並記差分として実装する。
 * 送信は組み立てたルール Markdown 全文 (raw text)。422 の
 * validation_error.rule_text はフォーム上部にそのまま表示する。
 */
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import {
  buildRuleMarkdown,
  currentRuleMarkdown,
  detailToFormValues,
  EMPTY_RULE_FORM,
  RULE_BODY_SECTIONS,
  validateRuleForm,
  type RuleFormValues,
} from "./markdown";
import { describeError, defaultRulesRuntime, type RulesRuntime } from "./runtime";
import { diffLines } from "./diff";
import { RULE_CATEGORY_LABELS_JA, RULE_TYPE_LABELS_JA } from "@/lib/status";
import type { RuleDetailDto } from "@/lib/types";
import styles from "./rules.module.css";

export interface RuleEditorScreenProps {
  /** null なら新規作成、指定なら改訂 (edit)。 */
  ruleId?: string | null;
  runtime?: Partial<RulesRuntime>;
}

const FIELD_LABELS: ReadonlyArray<{ key: keyof RuleFormValues; label: string; type: "text" | "select" | "textarea"; options?: readonly string[] }> = [
  { key: "title", label: "タイトル", type: "text" },
  { key: "category", label: "カテゴリ", type: "select", options: Object.keys(RULE_CATEGORY_LABELS_JA) },
  { key: "ruleType", label: "種別", type: "select", options: Object.keys(RULE_TYPE_LABELS_JA) },
  { key: "priority", label: "優先度", type: "text" },
  { key: "applicableTo", label: "適用対象 (カンマ区切り)", type: "text" },
  { key: "tags", label: "タグ (カンマ区切り)", type: "text" },
];

// 無指定時の runtime は共有の不変オブジェクトにする。毎レンダーごとの新規
// リテラルだと resolved が不安定になり、編集ロード effect が再走して入力値を
// 初期値で上書きしてしまう。
const EMPTY_RUNTIME: Partial<RulesRuntime> = {}

export default function RuleEditorScreen({
  ruleId = null,
  runtime = EMPTY_RUNTIME,
}: RuleEditorScreenProps) {
  const resolved = useMemo<RulesRuntime>(() => ({ ...defaultRulesRuntime, ...runtime }), [runtime]);
  const isEdit = ruleId !== null;

  const [values, setValues] = useState<RuleFormValues>(EMPTY_RULE_FORM);
  const [currentMarkdown, setCurrentMarkdown] = useState<string | null>(null);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Partial<Record<keyof RuleFormValues, string>>>({});
  const [submitting, setSubmitting] = useState(false);
  const [saved, setSaved] = useState<RuleDetailDto | null>(null);
  const loadSeq = useRef(0);

  useEffect(() => {
    if (!isEdit || ruleId === null) return;
    const controller = new AbortController();
    const seq = loadSeq.current + 1;
    loadSeq.current = seq;
    resolved.fetchRuleDetail(ruleId, controller.signal).then(
      (detail) => {
        if (loadSeq.current !== seq) return;
        setValues(detailToFormValues(detail));
        setCurrentMarkdown(currentRuleMarkdown(detail));
      },
      (error: unknown) => {
        if (loadSeq.current !== seq) return;
        setErrorText(describeError(error));
      },
    );
    return () => controller.abort();
  }, [resolved, ruleId, isEdit]);

  const draftMarkdown = useMemo(() => buildRuleMarkdown(values), [values]);
  const diffRows = useMemo(
    () => (isEdit && currentMarkdown !== null ? diffLines(currentMarkdown, draftMarkdown) : null),
    [isEdit, currentMarkdown, draftMarkdown],
  );

  const handleChange = useCallback(
    (key: keyof RuleFormValues, value: string) => {
      setValues((prev) => ({ ...prev, [key]: value }));
      setErrorText(null);
    },
    [],
  );

  const handleSubmit = useCallback(
    async (event: FormEvent<HTMLFormElement>) => {
      event.preventDefault();
      const errors = validateRuleForm(values);
      setFieldErrors(errors);
      if (Object.keys(errors).length > 0) {
        setErrorText("必須項目を入力してください。");
        return;
      }
      if (isEdit && currentMarkdown !== null && currentMarkdown === draftMarkdown) {
        setErrorText("現在の内容と同一です。変更点がありません。");
        return;
      }
      setSubmitting(true);
      setErrorText(null);
      try {
        const savedDetail = isEdit
          ? await resolved.updateRule(ruleId, draftMarkdown)
          : await resolved.createRule(draftMarkdown);
        setSaved(savedDetail);
      } catch (error) {
        setErrorText(describeError(error));
      } finally {
        setSubmitting(false);
      }
    },
    [values, isEdit, ruleId, currentMarkdown, draftMarkdown, resolved],
  );

  if (saved) {
    return (
      <main className={styles.screen}>
        <div className="g-banner g-banner--info" role="status">
          <span className="g-banner__title">
            {isEdit
              ? `v${saved.currentVersion} として改訂を保存しました (承認待ち)`
              : "ルールを作成しました (承認待ち)"}
          </span>
          <p className="g-banner__description">
            <Link href={`/rules/${saved.ruleId}`}>詳細へ戻る</Link>
          </p>
        </div>
      </main>
    );
  }

  return (
    <main className={styles.screen}>
      <header className={styles.header}>
        <h1 className={styles.title}>{isEdit ? "ルール編集" : "ルール新規作成"}</h1>
        <div className={styles.headerActions}>
          <Link className="g-btn g-btn--sm g-btn--outlined" href={isEdit ? `/rules/${ruleId}` : "/rules"}>
            {isEdit ? "詳細へ戻る" : "一覧へ戻る"}
          </Link>
        </div>
      </header>

      {errorText ? (
        <div className="g-banner g-banner--critical" role="alert">
          <span className="g-banner__title">保存できません</span>
          <p className="g-banner__description">{errorText}</p>
        </div>
      ) : null}
      <p className={styles.note}>
        保存すると新しい version が「承認待ち」になり、承認されると有効になります。
      </p>

      <form className={styles.editorForm} onSubmit={handleSubmit} noValidate>
        {FIELD_LABELS.map(({ key, label, type, options }) => (
          <div className={styles.field} key={key}>
            <label htmlFor={`rule-${key}`}>
              {label}
              {isEdit && key === "category" ? " (変更不可)" : ""}
            </label>
            {type === "select" ? (
              <select
                id={`rule-${key}`}
                disabled={isEdit && key === "category"}
                value={values[key]}
                onChange={(event) => handleChange(key, event.target.value)}
              >
                {(options ?? []).map((option) => (
                  <option key={option} value={option}>
                    {(key === "category" ? RULE_CATEGORY_LABELS_JA : RULE_TYPE_LABELS_JA)[option] ??
                      option}
                  </option>
                ))}
              </select>
            ) : (
              <input
                id={`rule-${key}`}
                className="g-text-field"
                type="text"
                value={values[key]}
                onChange={(event) => handleChange(key, event.target.value)}
              />
            )}
            {fieldErrors[key] ? (
              <span className={styles.fieldError} role="alert">
                {fieldErrors[key]}
              </span>
            ) : null}
          </div>
        ))}

        {RULE_BODY_SECTIONS.map(({ key, heading }) => (
          <div className={`${styles.field} ${styles.fieldWide}`} key={key}>
            <label htmlFor={`rule-${key}`}>{heading}</label>
            <textarea
              id={`rule-${key}`}
              rows={4}
              value={values[key]}
              onChange={(event) => handleChange(key, event.target.value)}
            />
            {fieldErrors[key] ? (
              <span className={styles.fieldError} role="alert">
                {fieldErrors[key]}
              </span>
            ) : null}
          </div>
        ))}

        <div className={styles.actions}>
          <button className="g-btn g-btn--primary" type="submit" disabled={submitting}>
            {submitting ? "保存中…" : isEdit ? "改訂を保存" : "ルールを作成"}
          </button>
        </div>
      </form>

      <section className={styles.diffSection} aria-label="前後の差分">
        <h2 className={styles.sectionHeading}>{isEdit ? "変更前 / 編集中の並記差分" : "生成される Markdown"}</h2>
        {isEdit && currentMarkdown === null && !errorText ? (
          <div className="g-skeleton" style={{ height: "12rem" }} />
        ) : (
          <div className={styles.diffColumns}>
            {diffRows ? (
              <ol className={styles.diffList}>
                {diffRows.map((row, index) => (
                  <li key={index} className={styles[`diff_${row.kind}`]}>
                    <span className={styles.diffBefore}>{row.beforeLine ?? ""}</span>
                    <span className={styles.diffAfter}>{row.afterLine ?? ""}</span>
                  </li>
                ))}
              </ol>
            ) : (
              <pre className={styles.markdownPreview}>{draftMarkdown}</pre>
            )}
          </div>
        )}
      </section>
    </main>
  );
}
