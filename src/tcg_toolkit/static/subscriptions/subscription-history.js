// Turns the change points of GET /api/subscriptions/{id}/history into drawable data.
// Points exist only where something changed, so each value holds until the next point.

// Sold out is zero even when the shop gives no number; in stock without a number stays unknown.
export const stockValue = point => point.stock_status === 'out_of_stock' ? 0
  : point.stock_status === 'in_stock' ? point.stock_quantity ?? null : null;

export function historySeries(points, checkedAt = null) {
  const start = points[0].at, last = points.at(-1).at;
  // Ends at the last check, not now: later values have not been checked yet.
  const end = Math.max(last, checkedAt ?? last, start + 3600);
  const spans = value => points.map((point, index) => ({from: point.at, to: points[index + 1]?.at ?? end, value: value(point), status: point.stock_status}));
  const stock = [];
  for (const span of spans(stockValue)) {
    const previous = stock.at(-1);
    if (previous && previous.value === span.value && previous.status === span.status) previous.to = span.to;
    else stock.push(span);
  }
  return {start, end, price: spans(point => point.price ?? null).map(({from, to, value}) => ({from, to, value})), stock,
    // Without any actual count, a numeric stock axis would only show a meaningless zero.
    counted: points.some(point => stockValue(point) > 0)};
}

// Newest first; `delta` compares with the previous record that had a price.
export function historyRows(points) {
  let previous = null;
  return points.map((point, index) => {
    const delta = point.price == null || previous == null ? null : point.price - previous;
    previous = point.price ?? previous;
    return {...point, delta, initial: index === 0};
  }).reverse();
}

export function priceSummary(points) {
  const prices = points.map(point => point.price).filter(price => price != null);
  return {current: points.at(-1).price ?? null, low: prices.length ? Math.min(...prices) : null,
    high: prices.length ? Math.max(...prices) : null};
}

// Round ticks whose first and last values enclose the data.
export function niceTicks(min, max, {integer = false, zero = false, count = 4} = {}) {
  if (zero) min = Math.min(0, min);
  if (min === max) {
    const pad = Math.max(Math.abs(max) * .1, integer ? 1 : .01);
    if (!zero) min = Math.max(0, min - pad);
    max += pad;
  }
  const rough = (max - min) / (count - 1), power = 10 ** Math.floor(Math.log10(rough));
  let step = [1, 2, 5, 10].find(factor => factor * power >= rough * .999) * power;
  if (integer) step = Math.max(1, Math.round(step));
  const first = Math.floor(min / step + 1e-9), last = Math.ceil(max / step - 1e-9);
  return Array.from({length: last - first + 1}, (_, index) => Number(((first + index) * step).toPrecision(12)));
}

// Whole-number ticks from zero with the same number of steps as the price axis,
// so both axes share one set of grid lines.
export function alignedTicks(max, steps) {
  const rough = Math.max(1, max / steps), power = 10 ** Math.floor(Math.log10(rough));
  const step = Math.ceil([1, 2, 2.5, 5, 10].find(factor => factor * power >= rough * .999) * power);
  return Array.from({length: steps + 1}, (_, index) => index * step);
}

// The point whose values were in effect at that time.
export function pointAt(points, at) {
  let found = 0;
  points.forEach((point, index) => { if (point.at <= at) found = index; });
  return found;
}

// Shortest visible window: checks run at most hourly, so less would show nothing new.
export const MIN_WINDOW = 6 * 3600;
// Keeps a window inside the recorded time, preserving its length where possible.
export function clampWindow({start, end}, from, to) {
  const length = Math.min(end - start, Math.max(MIN_WINDOW, to - from));
  if (to - from < length) from = (from + to - length) / 2;
  from = Math.min(Math.max(from, start), end - length);
  return {from, to: from + length};
}
// Zooms around a fixed moment; factor < 1 zooms in.
export function zoomWindow(series, {from, to}, at, factor) {
  const length = Math.min(series.end - series.start, Math.max(MIN_WINDOW, (to - from) * factor));
  const start = at - (at - from) / (to - from) * length;
  return clampWindow(series, start, start + length);
}
// The parts of the spans that fall inside the window.
export const visibleSpans = (spans, {from, to}) => spans.filter(span => span.to > from && span.from < to)
  .map(span => ({...span, from: Math.max(span.from, from), to: Math.min(span.to, to)}));
