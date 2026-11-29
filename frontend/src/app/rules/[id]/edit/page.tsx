import RuleEditorScreen from "@/components/rules/RuleEditorScreen";

export const metadata = { title: "ルール編集 | 家庭の AI" };

export default async function EditRulePage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  return <RuleEditorScreen ruleId={decodeURIComponent(id)} />;
}
