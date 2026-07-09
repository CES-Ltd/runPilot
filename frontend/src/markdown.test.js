import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import Markdown from './components/Markdown.jsx';

const render = (md) =>
  renderToStaticMarkup(React.createElement(Markdown, { children: md }));

describe('Markdown chart rendering', () => {
  it('renders a ```chart block as an inline SVG chart', () => {
    const md = [
      'Here is the trend:',
      '',
      '```chart',
      JSON.stringify({
        type: 'bar', title: 'Vibration (mm/s)',
        x: ['capper', 'filler', 'compressor'],
        series: [{ name: 'mm/s', data: [1.8, 2.2, 3.1] }],
      }),
      '```',
    ].join('\n');
    const html = render(md);
    expect(html).toContain('<svg');
    expect(html).toContain('Vibration (mm/s)');
    expect(html).toMatch(/<rect/); // bars
    expect(html).not.toContain('"series"'); // raw JSON not shown
  });

  it('renders a line chart with a polyline', () => {
    const md = '```chart\n' + JSON.stringify({
      type: 'line', title: 'Temp', x: [1, 2, 3],
      series: [{ name: 't', data: [10, 20, 15] }],
    }) + '\n```';
    expect(render(md)).toMatch(/<polyline/);
  });

  it('falls back to a code block on malformed chart JSON', () => {
    const html = render('```chart\nnot json\n```');
    expect(html).toContain('<pre'); // graceful — no crash
    expect(html).not.toContain('<svg');
  });

  it('renders normal markdown (bold, tables) without charts', () => {
    const html = render('**hot** and a value');
    expect(html).toContain('<strong>hot</strong>');
  });
});
