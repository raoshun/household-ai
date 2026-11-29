import RuleDetailScreen from "@/components/rules/RuleDetailScreen";

export const metadata = { title: "ルール詳細 | 家庭の AI" };

export default async function RulePage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  return <RuleDetailScreen ruleId={decodeURIComponent(id)} />;
}
