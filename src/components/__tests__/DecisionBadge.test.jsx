import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { LangProvider } from '../../i18n.jsx';
import { DecisionBadge } from '../PricePanel.jsx';

const COMPONENTS = { agreement: 0.5, local: 0.4, size: 0.3, district: 0.2 };

function render(decision) {
  return renderToStaticMarkup(
    <LangProvider>
      <DecisionBadge decision={decision} />
    </LangProvider>,
  );
}

describe('DecisionBadge with the P(within 10%) score (v2)', () => {
  it('shows the probability as a percentage and hides the WQS details', () => {
    const html = render({ label: 'accept', score: 0.8731, components: COMPONENTS, p_within10: 0.8731, alpha: 0.36, beta: 0.2 });
    expect(html).toContain('Chance of being within 10%');
    expect(html).toContain('87%');
    expect(html).toContain('About half of estimates like this were within 10% on held-out data');
    expect(html).not.toContain('Quality score (WQS)');
    expect(html).not.toContain('Model agreement');
    expect(html).not.toContain('<details');
  });

  it('uses the v2 defer hint', () => {
    const html = render({ label: 'defer', score: 0.25, components: COMPONENTS, p_within10: 0.25, alpha: 0.36, beta: 0.2 });
    expect(html).toContain('Not confident enough for a single price; use the range');
    expect(html).toContain('25%');
  });

  it('uses the v2 reject hint', () => {
    const html = render({ label: 'reject', score: 0.1, components: COMPONENTS, p_within10: 0.1, alpha: 0.36, beta: 0.2 });
    expect(html).toContain('Few comparables; the price may be far off');
    expect(html).not.toContain('Quality score (WQS)');
  });
});

describe('DecisionBadge with the legacy WQS score (no p_within10)', () => {
  it('keeps the WQS label, score and component details', () => {
    const html = render({ label: 'accept', score: 0.77, components: COMPONENTS, alpha: 0.36, beta: 0.2 });
    expect(html).toContain('Quality score (WQS)');
    expect(html).toContain('0.77');
    expect(html).toContain('Model agreement');
    expect(html).toContain('Models agree and comparables are plentiful');
    expect(html).not.toContain('Chance of being within 10%');
  });

  it('renders nothing without a decision', () => {
    expect(render(null)).toBe('');
  });
});
