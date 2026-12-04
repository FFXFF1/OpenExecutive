import { redirect } from "next/navigation";

// Playbooks were retired; an old link to them opens Workflows.
export default function SkillsPage() {
  redirect("/jobs");
}
