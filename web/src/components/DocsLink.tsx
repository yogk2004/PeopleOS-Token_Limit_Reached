import { BookOpen } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../lib/api";

let cached: Promise<string> | null = null;
/** Where the in-product Docs links point: the repository's docs folder (asked once per session). */
export function docsBase(): Promise<string> {
  cached ??= api<{ url: string }>("/api/docs/base").then((r) => r.url).catch(() => "/docs");
  return cached;
}

/** "Docs: Section" link to the exact section of a public document. */
export function DocsLink({ file, anchor, children }: { file: string; anchor?: string; children: React.ReactNode }) {
  const [base, setBase] = useState<string>("/docs");
  useEffect(() => { void docsBase().then(setBase); }, []);
  const href = `${base}/${file}${anchor ? `#${anchor}` : ""}`;
  return (
    <a href={href} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1.5 text-xs font-semibold text-primary hover:underline" title={`Opens docs/${file}${anchor ? `#${anchor}` : ""}`}>
      <BookOpen size={14} /> Docs: {children}
    </a>
  );
}
