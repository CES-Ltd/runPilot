import React from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import Chart from './Chart.jsx';

/* Rich markdown for LLM output — GFM (tables, lists, code, strikethrough),
   themed by the `.md` block in styles.css. react-markdown renders no raw
   HTML by default, so operator-facing text stays XSS-safe even when tag
   names / alarm messages flow into the model's context. Links open in a
   new tab and can't carry javascript: URLs (default url transform).
   A fenced ```chart block (JSON) renders as an inline SVG chart. */

function rawCode(node) {
  const code = node?.children?.[0];
  if (code?.tagName !== 'code') return null;
  const cls = code.properties?.className || [];
  if (!cls.includes('language-chart')) return null;
  return code.children?.[0]?.value ?? '';
}

export default function Markdown({ children, className = '' }) {
  return (
    <div className={`md ${className}`.trim()}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a: ({ node, ...props }) => (
            <a {...props} target="_blank" rel="noreferrer noopener" />
          ),
          pre: ({ node, children: kids }) => {
            const raw = rawCode(node);
            if (raw != null) {
              try {
                return <Chart spec={JSON.parse(raw)} />;
              } catch {
                /* malformed — fall through to a normal code block */
              }
            }
            return <pre>{kids}</pre>;
          },
        }}
      >
        {children || ''}
      </ReactMarkdown>
    </div>
  );
}
