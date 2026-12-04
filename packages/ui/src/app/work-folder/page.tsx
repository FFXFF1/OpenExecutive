"use client";

import Link from "next/link";

import WorkFolderPanel from "@/components/workFolder/WorkFolderPanel";

export default function WorkFolderPage() {
  return (
    <div className="flex flex-col h-full bg-surface text-fg">
      <main className="flex-1 overflow-y-auto px-4 sm:px-6 py-8">
        <div className="max-w-5xl mx-auto">
          <div className="mb-6 min-w-0 max-w-2xl">
            <p className="mb-1 text-sm text-fg-muted">
              <Link href="/artifacts" className="hover:underline">
                Made for you
              </Link>
            </p>
            <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-fg mb-2">Work folder</h1>
            <p className="text-[15px] text-fg-muted">
              Files kept between jobs, so work in one chat, workflow or background run can pick up where another left off.
            </p>
          </div>
          <WorkFolderPanel />
        </div>
      </main>
    </div>
  );
}
