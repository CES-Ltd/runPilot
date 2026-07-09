import React from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';

/* Rich markdown for LLM output — GFM (tables, lists, code, strikethrough),
   themed by the `.md` block in styles.css. react-markdown renders no raw
   HTML by default, so operator-facing text stays XSS-safe even when tag
   names / alarm messages flow into the model's context. Links open in a
   new tab and can't carry javascript: URLs (default url transform). */
export default function Markdown({ children, className = '' }) {
  return (
    <div className={`md ${className}`.trim()}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a: ({ node, ...props }) => (
            <a {...props} target="_blank" rel="noreferrer noopener" />
          ),
        }}
      >
        {children || ''}
      </ReactMarkdown>
    </div>
  );
}
