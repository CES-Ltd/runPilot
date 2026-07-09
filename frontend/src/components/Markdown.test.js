import { describe, it, expect } from 'vitest';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import Markdown from './Markdown.jsx';

// Deterministic check of the rich-markdown renderer (no browser/LLM):
// GFM tables, headings, bold, lists, code, and safe links must all render.
const SAMPLE = `## Capper vibration

The turret spindle shows **bearing wear**. Zones:

| Zone | RMS | Action |
|---|---|---|
| B | < 2.8 | run |
| C | 2.8–7.1 | plan bearing swap |

- inspect \`6205-2Z\`
- see [manual](https://example.com/capper)
`;

function html(md) {
  return renderToStaticMarkup(React.createElement(Markdown, null, md));
}

describe('Markdown', () => {
  it('renders GFM tables, headings, bold, lists, and code', () => {
    const out = html(SAMPLE);
    expect(out).toContain('<div class="md">');
    expect(out).toContain('<h2>Capper vibration</h2>');
    expect(out).toContain('<table>');
    expect(out).toContain('<th>Zone</th>');
    expect(out).toContain('<strong>bearing wear</strong>');
    expect(out).toContain('<li>');
    expect(out).toContain('<code>6205-2Z</code>');
  });

  it('opens links safely in a new tab', () => {
    const out = html(SAMPLE);
    expect(out).toContain('target="_blank"');
    expect(out).toContain('rel="noreferrer noopener"');
  });

  it('does not emit raw HTML from the model (XSS-safe by default)', () => {
    const out = html('Hello <img src=x onerror=alert(1)> world');
    expect(out).not.toContain('<img');
    expect(out).toContain('&lt;img');
  });

  it('handles empty/undefined content', () => {
    expect(html('')).toContain('<div class="md">');
    expect(renderToStaticMarkup(React.createElement(Markdown, null)))
      .toContain('<div class="md">');
  });
});
