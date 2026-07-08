import { describe, expect, it } from 'vitest';
import {
  configToGraph,
  graphToConfig,
  validateWiring,
  isValidConnection,
} from './serialize.js';

const TEMP_MONITOR = {
  id: 'temp-monitor',
  name: 'Temperature Monitoring',
  enabled: true,
  sources: ['plc-opcua-01.motor_temp'],
  transforms: [
    { id: 'avg', type: 'rolling_average', params: { window_size: 10 }, inputs: [] },
    {
      id: 'alert',
      type: 'threshold_check',
      params: { hi: 85.0, lo: 15.0, severity: 'high' },
      inputs: ['avg'],
    },
  ],
  destinations: ['mqtt-out'],
  error_policy: 'skip_and_log',
};

describe('serialize round-trip', () => {
  it('config -> graph -> config is lossless', () => {
    const { nodes, edges } = configToGraph(TEMP_MONITOR, {});
    const { config } = graphToConfig(nodes, edges, TEMP_MONITOR);
    expect(config).toEqual(TEMP_MONITOR);
  });

  it('root transforms connect to every source; leaves to every destination', () => {
    const fanned = {
      ...TEMP_MONITOR,
      sources: ['d1.a', 'd1.b'],
      transforms: [
        { id: 't1', type: 'rename', params: {}, inputs: [] },
        { id: 't2', type: 'rename', params: {}, inputs: [] },
      ],
      destinations: ['mqtt-out', 'http-out'],
    };
    const { nodes, edges } = configToGraph(fanned, {});
    // 2 sources x 2 root transforms + 2 leaves x 2 destinations
    expect(edges).toHaveLength(8);
    expect(validateWiring(nodes, edges)).toHaveLength(0);
    const { config } = graphToConfig(nodes, edges, fanned);
    expect(config).toEqual(fanned);
  });

  it('validateWiring reports a missing source edge and fix restores it', () => {
    const { nodes, edges } = configToGraph(TEMP_MONITOR, {});
    const broken = edges.filter((e) => !e.source.startsWith('src:'));
    const missing = validateWiring(nodes, broken);
    expect(missing).toHaveLength(1);
    const { config } = graphToConfig(nodes, [...broken, ...missing], TEMP_MONITOR);
    expect(config).toEqual(TEMP_MONITOR);
  });

  it('preserves node positions through the ui blob', () => {
    const ui = { 't:avg': { x: 123, y: 45 } };
    const { nodes, edges } = configToGraph(TEMP_MONITOR, ui);
    const avg = nodes.find((n) => n.id === 't:avg');
    expect(avg.position).toEqual({ x: 123, y: 45 });
    const out = graphToConfig(nodes, edges, TEMP_MONITOR);
    expect(out.ui['t:avg']).toEqual({ x: 123, y: 45 });
  });

  it('connection rules: source->transform->destination only', () => {
    const src = { type: 'source' };
    const t = { type: 'transform' };
    const dst = { type: 'destination' };
    expect(isValidConnection(src, t)).toBe(true);
    expect(isValidConnection(t, t)).toBe(true);
    expect(isValidConnection(t, dst)).toBe(true);
    expect(isValidConnection(src, dst)).toBe(false);
    expect(isValidConnection(dst, t)).toBe(false);
  });
});
