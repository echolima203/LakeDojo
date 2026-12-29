import type { ReactNode } from "react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

/** Markdown without raw HTML. Pictures from other sites are blocked by the page's security rules. */
export function SafeMarkdown({ children, components }: { children: string; components?: Components }) {
  return (
    <div className="markdown">
      <Markdown remarkPlugins={[remarkGfm]} components={{ a: Link, ...components }}>
        {children}
      </Markdown>
    </div>
  );
}

function Link({ href, children }: { href?: string; children?: ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noreferrer">
      {children}
    </a>
  );
}
