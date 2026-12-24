import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { LangProvider, strings } from '../../i18n.jsx';
import { ForecastSection } from '../PricePanel.jsx';
import { forecastPrice } from '../../lib/forecast';
import { formatBaht } from '../../lib/prediction';

const ESTIMATE = { predictedPrice: 1_000_000, lowerBound: 900_000, upperBound: 1_100_000 };
const fmt = (v) => formatBaht(v, { million: strings.en.mthb, baht: strings.en.thb });

function render(props) {
  return renderToStaticMarkup(
    <LangProvider>
      <ForecastSection {...props} />
    </LangProvider>,
  );
}

describe('ForecastSection', () => {
  afterEach(() => vi.useRealTimers());

  it('starts on 1 year, marked as pressed, in a labelled group', () => {
    const html = render({ estimate: ESTIMATE, propertyType: 'condo' });
    expect(html).toContain('role="group"');
    expect(html).toMatch(/aria-pressed="true"[^>]*>1 year<\/button>/);
    expect(html).toMatch(/aria-pressed="false"[^>]*>2 years<\/button>/);
    expect(html).toMatch(/aria-pressed="false"[^>]*>3 years<\/button>/);
  });

  it('shows the 1-year range as the headline and the middle below it', () => {
    const f = forecastPrice(ESTIMATE, 'condo', 1);
    const html = render({ estimate: ESTIMATE, propertyType: 'condo' });
    expect(html).toContain(`${fmt(f.low)} – ${fmt(f.high)}`);
    expect(html).toContain(`Middle: <span`);
    expect(html).toContain(fmt(f.mid));
    expect(html).toContain('+2.8%');
  });

  it('states how often the index rose over the period, without a probability for the range', () => {
    const html = render({ estimate: ESTIMATE, propertyType: 'condo' });
    expect(html).toContain('Since 2008, the index was higher at the end of 90% of all 1-year periods.');
    expect(html).toContain('not a promise');
    expect(html).not.toMatch(/probab|guarantee/i);
  });

  it('shows the staleness line only when the index ends more than 12 months before today', () => {
    vi.useFakeTimers({ now: new Date('2026-12-24') });
    expect(render({ estimate: ESTIMATE, propertyType: 'land' })).toContain('The index for this type ends at 2024-12');
    expect(render({ estimate: ESTIMATE, propertyType: 'condo' })).not.toContain('The index for this type ends at');
    vi.setSystemTime(new Date('2028-01-15'));
    expect(render({ estimate: ESTIMATE, propertyType: 'condo' })).toContain('The index for this type ends at 2026-10');
  });

  it('has a How this is calculated disclosure and a source link that opens in a new tab', () => {
    const html = render({ estimate: ESTIMATE, propertyType: 'condo' });
    expect(html).toContain('<details');
    expect(html).toContain('How this is calculated');
    expect(html).toContain('href="https://data.bis.org/topics/DPP"');
    expect(html).toContain('target="_blank"');
    expect(html).toContain('rel="noreferrer"');
  });

  it('renders nothing when there is no forecast', () => {
    expect(render({ estimate: { ...ESTIMATE, predictedPrice: 0 }, propertyType: 'condo' })).toBe('');
  });
});
