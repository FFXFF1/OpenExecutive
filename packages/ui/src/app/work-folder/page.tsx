import { redirect } from "next/navigation";

// The work folder is a tab of Documents; an old link to its own page opens it.
export default function WorkFolderPage() {
  redirect("/artifacts?tab=work-folder");
}
