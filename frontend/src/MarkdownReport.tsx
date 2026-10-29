import { Fragment, type ReactNode } from "react";

function safeUrl(value: string) {
  const candidate = value.trim();
  if (!candidate || /^(?:javascript|data|vbscript):/i.test(candidate)) return undefined;
  try { const url = new URL(candidate, window.location.href); return ["http:", "https:", "mailto:"].includes(url.protocol) ? candidate : undefined; }
  catch { return undefined; }
}

function InlineMarkdown({ source, depth = 0 }: { source: string; depth?: number }) {
  if (depth > 5) return <>{source}</>;
  const token = /(!?\[([^\]]+)\]\(([^)\s]+)(?:\s+"([^"]*)")?\)|`([^`]+)`|\*\*([^*]+)\*\*|__([^_]+)__|~~([^~]+)~~|\*([^*]+)\*|_([^_]+)_)/g;
  const output: ReactNode[] = [];
  let cursor = 0;
  for (const match of source.matchAll(token)) {
    const index = match.index ?? cursor;
    if (index > cursor) output.push(source.slice(cursor, index));
    if (match[1].startsWith("![")) output.push(match[1]);
    else if (match[2] !== undefined) {
      const href = safeUrl(match[3]);
      output.push(href ? <a key={index} href={href} target="_blank" rel="noopener noreferrer" title={match[4]}><InlineMarkdown source={match[2]} depth={depth + 1} /></a> : match[1]);
    } else if (match[5] !== undefined) output.push(<code key={index}>{match[5]}</code>);
    else {
      const content = match[6] ?? match[7] ?? match[8] ?? match[9] ?? match[10];
      const Tag = match[6] !== undefined || match[7] !== undefined ? "strong" : match[8] !== undefined ? "del" : "em";
      output.push(<Tag key={index}><InlineMarkdown source={content} depth={depth + 1} /></Tag>);
    }
    cursor = index + match[0].length;
  }
  if (cursor < source.length) output.push(source.slice(cursor));
  return <>{output.map((part, index) => <Fragment key={index}>{part}</Fragment>)}</>;
}

function MarkdownReport({ value, renderCode }: { value: string; renderCode?: (code: string, language: string) => ReactNode }) {
  const lines = value.replace(/\r\n?/g, "\n").replace(/([.!?])(?=#{1,6}\s)/g, "$1\n\n").split("\n");
  const blocks: ReactNode[] = [];
  const isList = (line: string) => /^\s*(?:[-+*]|\d+[.)])\s+/.test(line);
  const tableCells = (line: string) => line.trim().replace(/^\|/, "").replace(/\|$/, "").split(/(?<!\\)\|/).map(cell => cell.replace(/\\\|/g, "|").trim());
  const isTableSeparator = (line: string) => /^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(line);
  for (let index = 0; index < lines.length;) {
    const line = lines[index];
    if (!line.trim()) { index++; continue; }
    const fence = line.match(/^\s{0,3}(```+|~~~+)(.*)$/);
    if (fence) {
      const code: string[] = [];
      index++;
      while (index < lines.length && !new RegExp(`^\\s{0,3}${fence[1][0]}{${fence[1].length},}\\s*$`).test(lines[index])) code.push(lines[index++]);
      if (index < lines.length) index++;
      blocks.push(<Fragment key={`code-${index}`}>{renderCode ? renderCode(code.join("\n"), fence[2].trim()) : <pre><code>{code.join("\n")}</code></pre>}</Fragment>);
      continue;
    }
    const heading = line.match(/^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$/);
    if (heading) { const Tag = `h${heading[1].length}` as keyof JSX.IntrinsicElements; blocks.push(<Tag key={`heading-${index}`}><InlineMarkdown source={heading[2]} /></Tag>); index++; continue; }
    if (/^\s{0,3}(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)) { blocks.push(<hr key={`hr-${index++}`} />); continue; }
    if (line.includes("|") && index + 1 < lines.length && isTableSeparator(lines[index + 1])) {
      const headers = tableCells(line);
      const alignments = tableCells(lines[index + 1]).map(cell => cell.startsWith(":") && cell.endsWith(":") ? "center" : cell.endsWith(":") ? "right" : "left");
      index += 2;
      const rows: string[][] = [];
      while (index < lines.length && lines[index].includes("|") && lines[index].trim()) rows.push(tableCells(lines[index++]));
      blocks.push(<div className="repository-markdown-table" key={`table-${index}`}><table><thead><tr>{headers.map((cell, column) => <th key={column} style={{ textAlign: alignments[column] as "left" | "center" | "right" }}><InlineMarkdown source={cell} /></th>)}</tr></thead><tbody>{rows.map((row, rowIndex) => <tr key={rowIndex}>{headers.map((_, column) => <td key={column} style={{ textAlign: alignments[column] as "left" | "center" | "right" }}><InlineMarkdown source={row[column] || ""} /></td>)}</tr>)}</tbody></table></div>);
      continue;
    }
    if (/^\s{0,3}>/.test(line)) {
      const quote: string[] = [];
      while (index < lines.length && /^\s{0,3}>/.test(lines[index])) quote.push(lines[index++].replace(/^\s{0,3}>\s?/, ""));
      blocks.push(<blockquote key={`quote-${index}`}><p><InlineMarkdown source={quote.join(" ")} /></p></blockquote>);
      continue;
    }
    if (isList(line)) {
      const ordered = /^\s*\d/.test(line);
      const items: ReactNode[] = [];
      while (index < lines.length && isList(lines[index]) && /^\s*\d/.test(lines[index]) === ordered) {
        const item = lines[index++].match(/^\s*(?:[-+*]|\d+[.)])\s+(.*)$/)![1];
        const task = item.match(/^\[([ xX])\]\s+(.*)$/);
        items.push(<li key={index}>{task && <><input type="checkbox" disabled checked={task[1].toLowerCase() === "x"} /> </>}<InlineMarkdown source={task?.[2] || item} /></li>);
      }
      const Tag = ordered ? "ol" : "ul";
      blocks.push(<Tag key={`list-${index}`}>{items}</Tag>);
      continue;
    }
    const paragraph = [line.trim()];
    index++;
    while (index < lines.length && lines[index].trim() && !/^\s{0,3}(?:#{1,6}\s|```+|~~~+|>|(?:-{3,}|\*{3,}|_{3,})\s*$)/.test(lines[index]) && !isList(lines[index])) paragraph.push(lines[index++].trim());
    blocks.push(<p key={`paragraph-${index}`}><InlineMarkdown source={paragraph.join(" ")} /></p>);
  }
  return <article className="repository-markdown">{blocks}</article>;
}


export { MarkdownReport };
