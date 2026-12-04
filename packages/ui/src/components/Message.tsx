"use client";

import { useEffect, useMemo, useState, type ReactNode } from "react";
import Link from "next/link";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { remarkLineBreaks } from "@/lib/lineBreaks";
import AnswerSourcesFooter from "@/components/AnswerSourcesFooter";
import BrandMark from "@/components/BrandMark";
import OverflowMenu from "@/components/ui/OverflowMenu";
import type { AnswerSources } from "@/lib/answerSources";
import { htmlLinks, opensInNewTab } from "@/lib/htmlLinks";
import type { ActionTaken } from "@/lib/api";
import { dropReplaced, groupActions, heldCardIds, opensDetails, type ChipGroup } from "@/lib/actionChips";
import { linkCardMentions } from "@/lib/cardMentions";
import { loadsInline } from "@/lib/markdownImages";
import { isMailboxLink } from "@/lib/replyCards";
import { hostOf } from "@/lib/url";
import { initials } from "@/lib/initials";
import { longMessage, showAllLabel } from "@/lib/longMessage";
import FeatureName from "@/components/FeatureName";
import { ChatActionCards } from "@/components/ActionCards";
import ChatDraftCard from "@/components/ChatDraftCard";
import StepsChip from "@/components/StepsTimeline";
import type { TurnTimeline } from "@/lib/turnTimeline";
import { useExecutiveName } from "@/components/executive/ExecutiveStatusContext";

// A message someone sent. A long one (a pasted contract, a log) shows its
// first lines faded, with "Show all" to open it in place; display only, the
// whole text is what was sent (lib/longMessage).
function SentText({ content }: { content: string }) {
  const long = useMemo(() => longMessage(content), [content]);
  const [open, setOpen] = useState(false);
  if (!long.folds) return <p className="whitespace-pre-wrap">{content}</p>;
  return (
    <>
      <p
        className={
          open
            ? "whitespace-pre-wrap"
            : "whitespace-pre-wrap max-h-[9.75em] overflow-hidden [mask-image:linear-gradient(to_bottom,black_55%,transparent)]"
        }
      >
        {content}
      </p>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className="mt-1.5 text-[13px] font-medium text-fg-muted underline underline-offset-[3px] hover:text-fg"
      >
        {open ? "Show less" : showAllLabel(long)}
      </button>
    </>
  );
}

interface MessageProps {
  // A message of the person's own that the chat could move on into a new
  // chat, it and everything after it (the ⋯ menu's Move to a new chat).
  onMove?: () => void;
  role: "user" | "assistant";
  content: string;
  isStreaming?: boolean;
  // Inline action chips for assistant messages. Each chip represents a
  // side-effecting tool the Executive fired during this turn (DM sent,
  // workflow opened, person updated, alert flagged…). User messages
  // never have actions.
  actions?: ActionTaken[];
  // The user stopped this reply mid-stream. Renders a marker so a truncated
  // answer isn't read as a complete one — on reload too, since the flag is
  // persisted with the message.
  stopped?: boolean;
  // What the reply looked at, and any part of the analysis it had to leave
  // out. Shown once the reply has finished streaming.
  sources?: AnswerSources;
  // What the reply did, step by step: a chip above it that opens the
  // "What I did" timeline (components/StepsTimeline.tsx).
  steps?: TurnTimeline | null;
  onOpenSteps?: () => void;
  // Explicit 👍/👎 on a persisted reply. Rendered only when `onFeedback` is
  // given (the reply has a stored id) and the reply has finished streaming.
  feedback?: "up" | "down" | null;
  onFeedback?: (value: "up" | "down" | null) => void;
  // Shown under the text while the reply streams, e.g. the "still working"
  // line when the Executive goes quiet mid-reply to run a tool.
  status?: ReactNode;
  // The reply is waiting on a step: the typing cursor hides until the words
  // flow again.
  paused?: boolean;
  // The chat's last reply only: take the turn back and ask again.
  onRetry?: () => void;
  // The user's last message only: put it back in the composer to change.
  onEdit?: () => void;
  // A shared chat's messages from people: who wrote it. Someone else's sits
  // on the left under their name; the viewer's own stays on the right.
  author?: { name: string; mine: boolean };
  // Under a finished reply, after its action chips: the "Memory updated" chip.
  memory?: ReactNode;
  // Approve a card under this reply from the chat itself: the chat carries
  // on from there (ChatHeldActionCard). Off while a turn runs.
  onApproveCard?: (id: number, input?: Record<string, string>, allow?: boolean) => Promise<void> | void;
  approveDisabled?: boolean;
  // The chat shows this reply's cards itself, under it (a reply still
  // streaming: the cards stay put from before its first words).
  cardsShownBelow?: boolean;
}

// The small text buttons under a message (Copy, Try again, Edit).
const TOOL_BUTTON =
  "min-h-[2rem] px-2 rounded-md text-xs font-medium text-fg-muted hover:text-fg hover:bg-surface-overlay transition-colors";

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  const copy = () => {
    navigator.clipboard
      .writeText(text)
      .then(() => {
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      })
      .catch(() => {
        // No clipboard (an insecure page, or permission refused): nothing to show.
      });
  };
  return (
    <button type="button" onClick={copy} className={TOOL_BUTTON}>
      <span role="status">{copied ? "Copied" : "Copy"}</span>
    </button>
  );
}

function FeedbackButtons({
  value,
  onChange,
}: {
  value: "up" | "down" | null | undefined;
  onChange: (value: "up" | "down" | null) => void;
}) {
  const button = (kind: "up" | "down", glyph: string, label: string) => {
    const active = value === kind;
    return (
      <button
        type="button"
        aria-label={label}
        aria-pressed={active}
        title={label}
        onClick={() => onChange(active ? null : kind)}
        // An emoji ignores the text colour, so selection has to show some
        // other way: unselected ones are greyed out, the selected one is in
        // full colour on a ringed chip. Sized as a comfortable tap target.
        className={`min-w-[2rem] min-h-[2rem] px-2 rounded-md text-sm transition-all ${
          active
            ? "bg-indigo-500/15 ring-1 ring-indigo-400/70"
            : "grayscale opacity-50 hover:opacity-100 hover:grayscale-0"
        }`}
      >
        {glyph}
      </button>
    );
  };
  return (
    <div className="flex items-center gap-1" aria-label="Rate this reply">
      {button("up", "👍", "Helpful")}
      {button("down", "👎", "Not helpful")}
      {value && (
        <span className="ml-1 text-xs text-fg-muted" role="status">
          {value === "up" ? "Marked helpful" : "Marked not helpful"}
        </span>
      )}
    </div>
  );
}

function ChipBody({ summary, count }: { summary: string; count: number }) {
  return (
    <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] bg-emerald-500/10 border border-emerald-500/30 text-emerald-300">
      <span aria-hidden="true" className="text-[10px]">✓</span>
      <span>{summary}</span>
      {count > 1 && (
        <span className="rounded-full bg-emerald-400/20 px-1.5 font-semibold tabular-nums">
          ×{count}
        </span>
      )}
    </span>
  );
}

function ChipLink({ link, children }: { link: string; children: ReactNode }) {
  // A draft in your own mailbox (Act as me) opens in a new tab; every other
  // chip links inside the app.
  if (isMailboxLink(link)) {
    return (
      <a
        href={link}
        target="_blank"
        rel="noopener noreferrer"
        className="inline-flex items-center gap-1.5 hover:opacity-80 transition-opacity"
      >
        <FeatureName feature="act_as_me" className="text-[11px]" />
        {children}
      </a>
    );
  }
  return (
    <Link href={link} className="hover:opacity-80 transition-opacity">
      {children}
    </Link>
  );
}

// What each run of a chip looked at. A bottom sheet on a phone, a card under
// the chips from the tablet breakpoint up.
function ChipDetails({ group, onClose }: { group: ChipGroup; onClose: () => void }) {
  const count = group.runs.length;
  const rows = group.runs.filter((run) => run.target || run.link);
  return (
    <>
      <div
        aria-hidden="true"
        onClick={onClose}
        className="fixed inset-0 z-40 bg-black/40 sm:hidden"
      />
      <div
        role="dialog"
        aria-label={group.summary}
        className="fixed inset-x-0 bottom-0 z-50 rounded-t-2xl border-t border-border bg-surface-elevated p-4 pb-[calc(1rem+env(safe-area-inset-bottom,0px))] shadow-2xl sm:static sm:z-auto sm:mt-2 sm:max-w-sm sm:rounded-xl sm:border sm:p-3 sm:shadow-lg"
      >
        <div aria-hidden="true" className="mx-auto mb-3 h-1 w-10 rounded-full bg-fg-muted/40 sm:hidden" />
        <div className="flex items-center justify-between gap-3">
          <p className="text-sm font-semibold text-fg">
            {group.summary}
            {count > 1 && <span className="font-normal text-fg-muted"> · {count} times</span>}
          </p>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="min-h-[2rem] min-w-[2rem] rounded-md text-fg-muted hover:text-fg"
          >
            ✕
          </button>
        </div>
        {rows.length > 0 && (
          <ul className="mt-2 divide-y divide-border text-sm">
            {rows.map((run, i) => (
              <li key={i} className="py-2 break-words">
                {run.link ? (
                  <ChipLink link={run.link}>
                    <span className="text-accent">{run.target || "Open"}</span>
                  </ChipLink>
                ) : (
                  <span className="text-fg">{run.target}</span>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
    </>
  );
}

function ActionChips({ actions }: { actions: ActionTaken[] }) {
  const groups = useMemo(() => groupActions(actions), [actions]);
  const [open, setOpen] = useState<string | null>(null);
  const openGroup = groups.find((g) => g.key === open) ?? null;

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  return (
    <div className="mt-3">
      <div
        className="flex flex-wrap gap-1.5"
        aria-label={`${actions.length} action${actions.length === 1 ? "" : "s"} taken`}
      >
        {groups.map((group) => {
          const body = <ChipBody summary={group.summary} count={group.runs.length} />;
          if (opensDetails(group)) {
            const isOpen = open === group.key;
            return (
              <button
                key={group.key}
                type="button"
                aria-expanded={isOpen}
                onClick={() => setOpen(isOpen ? null : group.key)}
                className={`rounded-full transition-opacity hover:opacity-80 ${
                  isOpen ? "ring-2 ring-emerald-400/70 ring-offset-1 ring-offset-surface" : ""
                }`}
              >
                {body}
              </button>
            );
          }
          const link = group.runs[0]?.link;
          return link ? (
            <ChipLink key={group.key} link={link}>
              {body}
            </ChipLink>
          ) : (
            <span key={group.key}>{body}</span>
          );
        })}
      </div>
      {openGroup && <ChipDetails group={openGroup} onClose={() => setOpen(null)} />}
    </div>
  );
}

export default function Message({
  role,
  content,
  isStreaming,
  actions,
  stopped,
  sources,
  steps,
  onOpenSteps,
  feedback,
  onFeedback,
  status,
  paused,
  onRetry,
  onEdit,
  onMove,
  author,
  memory,
  onApproveCard,
  approveDisabled,
  cardsShownBelow,
}: MessageProps) {
  const executiveName = useExecutiveName();
  // Approval cards this reply left, shown under it (ActionCards).
  const cardIds = useMemo(() => heldCardIds(actions ?? []), [actions]);
  // Emails written as you (Act as me), shown under it with Send.
  const chatDrafts = useMemo(
    () => dropReplaced(actions ?? []).flatMap((a) => (a.draft && typeof a.draft.row === "number" ? [a.draft] : [])),
    [actions],
  );
  // A chip marked failed only ties a line to its step (a text that didn't
  // go): never shown.
  const shownChips = useMemo(() => dropReplaced(actions ?? []).filter((a) => !a.failed), [actions]);
  if (role === "user" && author && !author.mine) {
    return (
      <div className="flex gap-2.5 mb-6">
        <span
          aria-hidden
          className="mt-5 flex h-7 w-7 flex-shrink-0 items-center justify-center rounded-full bg-surface-overlay ring-1 ring-line text-[11px] font-semibold text-fg"
        >
          {initials(author.name)}
        </span>
        <div className="min-w-0">
          <div className="mb-1 text-xs font-medium text-fg-muted">{author.name}</div>
          <div className="max-w-xl px-4 py-3 rounded-2xl rounded-tl-sm bg-surface-elevated border border-line text-fg text-sm leading-relaxed">
            <SentText content={content} />
          </div>
        </div>
      </div>
    );
  }

  if (role === "user") {
    return (
      <div className="flex flex-col items-end mb-6">
        <div className="max-w-xl px-4 py-3 rounded-2xl rounded-tr-sm bg-surface-overlay text-fg text-sm leading-relaxed">
          <SentText content={content} />
        </div>
        {(onEdit || onMove) && (
          <div className="mt-1 flex items-center gap-1">
            {onEdit && (
              <button type="button" onClick={onEdit} className={TOOL_BUTTON}>
                Edit
              </button>
            )}
            {onMove && (
              <OverflowMenu
                label="More for this message"
                size="sm"
                items={[{ label: "Move to a new chat (this and everything after)", onSelect: onMove }]}
              />
            )}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="flex gap-3 sm:gap-4 mb-8">
      {/* Avatar. Hidden on phones, where its column would take an eighth of
          the width the answer needs. */}
      <div className="hidden sm:block flex-shrink-0 mt-1">
        <BrandMark size="md" />
      </div>

      {/* Content */}
      <div className="flex-1 min-w-0">
        {/* On phones the avatar column is hidden, so the logo heads the name. */}
        <div className="flex items-center gap-2 text-xs text-fg-muted mb-2 font-medium tracking-wide uppercase">
          <span className="sm:hidden">
            <BrandMark size="xs" />
          </span>
          {executiveName}
        </div>
        {steps && onOpenSteps && !isStreaming && <StepsChip timeline={steps} onOpen={onOpenSteps} />}
        <div className="prose prose-invert prose-sm max-w-none
          prose-code:px-1.5 prose-code:py-0.5 prose-code:rounded prose-code:text-xs prose-code:bg-surface-overlay prose-code:before:content-none prose-code:after:content-none
          prose-pre:bg-surface-overlay prose-pre:text-fg prose-pre:border
          prose-a:text-accent prose-a:no-underline hover:prose-a:underline">
          <ReactMarkdown
            remarkPlugins={[remarkGfm, remarkLineBreaks]}
            urlTransform={(url) => {
              // Block javascript: and data: URL schemes to prevent XSS via prompt injection
              if (/^(javascript|data|vbscript):/i.test(url)) return "";
              return url;
            }}
            components={{
              // A link to another site opens in a new tab, so the chat stays
              // open; an in-app link (/people, #…) opens in place.
              a: ({ node: _node, href, children, ...rest }) =>
                opensInNewTab(href) ? (
                  <a {...rest} href={href} target="_blank" rel="noopener noreferrer nofollow">
                    {children}
                  </a>
                ) : (
                  <a {...rest} href={href}>
                    {children}
                  </a>
                ),
              // An image from another site never loads by itself: its URL
              // could carry what the reply quotes (see loadsInline).
              img: ({ src, alt }) =>
                loadsInline(src) ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img src={src as string} alt={alt ?? ""} />
                ) : typeof src === "string" && src ? (
                  <a href={src} target="_blank" rel="noopener noreferrer nofollow">
                    {alt || "Image"} ({hostOf(src)})
                  </a>
                ) : null,
            }}
          >
            {linkCardMentions(htmlLinks(content))}
          </ReactMarkdown>
          {isStreaming && !paused && (
            <span className="inline-block w-0.5 h-4 bg-accent cursor-blink ml-0.5 align-text-bottom rounded-full" />
          )}
        </div>

        {status && <div className="mt-3">{status}</div>}

        {shownChips.length > 0 && <ActionChips actions={shownChips} />}

        {memory}

        {cardIds.length > 0 && !cardsShownBelow && <ChatActionCards ids={cardIds} onApprove={onApproveCard} approveDisabled={approveDisabled} />}

        {!isStreaming && chatDrafts.map((d) => <ChatDraftCard key={d.row} draft={d} />)}

        {sources && !isStreaming && <AnswerSourcesFooter sources={sources} />}

        {stopped && !isStreaming && (
          <p className="mt-2 text-xs text-fg-muted">Stopped by you</p>
        )}

        {!isStreaming && (content.trim() || onRetry || onFeedback) && (
          <div className="mt-2 flex flex-wrap items-center gap-1">
            {content.trim() && <CopyButton text={content} />}
            {onRetry && (
              <button type="button" onClick={onRetry} className={TOOL_BUTTON}>
                Try again
              </button>
            )}
            {onFeedback && <FeedbackButtons value={feedback} onChange={onFeedback} />}
          </div>
        )}
      </div>
    </div>
  );
}
