// Price and stock history of one subscribed card: a step chart with price on the left
// axis and stock on the right, plus the list of changes. Opened from the favorites page.
import {t, getLanguage} from '../i18n.js';
import {formatPrice} from '../shared/currency.js';
import {stockBadge} from '../catalog/stock-badge.js';
import {rarityBadge} from '../catalog/card-view.js';
import {historySeries, historyRows, priceSummary, niceTicks, alignedTicks, pointAt, stockValue,
  clampWindow, zoomWindow, visibleSpans} from './subscription-history.js';
const $ = id => document.getElementById(`subscription-history-${id}`);
const el = (tag, className = '', text = '') => {const node = document.createElement(tag); node.className = className; node.textContent = text; return node;};
function svg(tag, attributes = {}, text = '') {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text) node.textContent = text;
  return node;
}
const TOP = 28, BOTTOM = 24, HEIGHT = 260, STRIP = 6, DAY = 86400;
// Selectable time scales in days; null shows everything.
const RANGES = [1, 7, 30, 90, 365, null];

// `load(record, signal)` resolves to the API response; `currency()` to {currency, rate}.
export function bindSubscriptionHistory({load, currency}) {
  let current = null, active = null, plot = null, drag = null;
  const dialog = $('dialog'), charts = $('charts'), tooltip = $('tooltip');
  const number = value => value.toLocaleString(getLanguage(), {maximumFractionDigits: 2});
  const money = value => { const {currency: code, rate} = currency(); return formatPrice(value, code, rate, getLanguage()); };
  const yen = value => currency().currency === 'JPY' ? null : formatPrice(value, 'JPY', 1, getLanguage());
  const when = at => new Date(at * 1000).toLocaleString(getLanguage(), {dateStyle: 'medium', timeStyle: 'short'});

  function priceText(value, className = '') {
    const box = el('span', `converted-price ${className}`.trim());
    if (value == null) { box.textContent = '—'; return box; }
    box.append(el('span', '', money(value)));
    if (yen(value)) box.append(el('small', 'original-price', yen(value)));
    return box;
  }
  function renderSummary(points) {
    const summary = priceSummary(points);
    $('summary').replaceChildren(...['current', 'low', 'high'].map(name => {
      const tile = el('div', 'stat-tile');
      tile.append(el('span', 'stat-label', t(`subscription_history_${name}`)), priceText(summary[name], 'history-value'));
      return tile;
    }));
  }
  function renderRows(points) {
    $('rows').replaceChildren(...historyRows(points).map(row => {
      const line = el('tr'), price = el('td'), stock = el('td');
      price.append(priceText(row.price));
      if (row.initial) price.append(el('span', 'history-delta', t('subscription_history_initial')));
      else if (row.delta) price.append(el('span', 'history-delta', (row.delta > 0 ? '+' : '−') + money(Math.abs(row.delta))));
      stock.append(stockBadge(row));
      line.append(el('td', 'history-time', when(row.at)), price, stock);
      return line;
    }));
  }

  function timeTicks({from, to}, width) {
    const count = Math.min(5, Math.max(2, Math.floor(width / 130)));
    const years = new Date(from * 1000).getFullYear() !== new Date(to * 1000).getFullYear();
    const format = {month: 'numeric', day: 'numeric', ...(years ? {year: 'numeric'} : {}),
      ...(to - from < count * DAY ? {hour: '2-digit', minute: '2-digit', hour12: false} : {})};
    return Array.from({length: count}, (_, index) => {
      const at = from + (to - from) * index / (count - 1);
      return {at, label: new Date(at * 1000).toLocaleString(getLanguage(), format), anchor: index === 0 ? 'start' : index === count - 1 ? 'end' : 'middle'};
    });
  }
  // Consecutive known spans join into steps; an unknown span breaks the line.
  function stepPath(spans, x, y) {
    let path = '', joined = false;
    for (const {from, to, value} of spans) {
      if (value == null) { joined = false; continue; }
      path += `${joined ? 'V' : `M${x(from)} `}${y(value)}H${x(to)}`;
      joined = true;
    }
    return path;
  }
  function legendEntry(className, key) {
    const entry = el('span'); entry.append(el('i', className), t(key)); return entry;
  }
  function renderRanges() {
    const length = current.series.end - current.series.start;
    $('ranges').replaceChildren(...RANGES.map(days => {
      const button = el('button', 'secondary compact', days ? t('subscription_history_days', {count: days}) : t('all')); button.type = 'button';
      button.setAttribute('aria-pressed', String(current.range === days));
      // A scale longer than the record would look the same as "All".
      button.disabled = days !== null && days * DAY >= length;
      button.addEventListener('click', () => {
        const {start, end} = current.series;
        current.range = days; current.view = clampWindow(current.series, days ? end - days * DAY : start, end);
        renderChart();
        $('ranges').children[RANGES.indexOf(days)].focus();
      });
      return button;
    }));
  }
  function setView(view, range) {
    const {start, end} = current.series;
    current.view = view; current.range = view.to - view.from >= end - start ? null : range;
    renderChart();
  }
  function renderChart() {
    deselect(); plot = null;
    if (!current?.points || !charts.clientWidth) return;
    renderRanges();
    const {series, view} = current, {currency: code, rate} = currency();
    const price = visibleSpans(series.price, view).map(span => ({...span, value: span.value == null ? null : span.value * rate}));
    const stock = visibleSpans(series.stock, view);
    // Both axes fit what is visible, so small changes stay readable when zoomed in.
    const prices = price.filter(span => span.value != null).map(span => span.value);
    const priceTicks = prices.length ? niceTicks(Math.min(...prices), Math.max(...prices), {integer: code === 'JPY'}) : [];
    const steps = priceTicks.length - 1 || 4;
    const stockTicks = series.counted ? alignedTicks(Math.max(0, ...stock.map(span => span.value ?? 0)), steps) : [];
    const room = ticks => ticks.length ? Math.max(36, ...ticks.map(tick => 14 + 7 * number(tick).length)) : 12;
    const width = Math.max(240, charts.clientWidth), left = room(priceTicks), right = width - room(stockTicks), bottom = HEIGHT - BOTTOM;
    const x = at => left + (at - view.from) / (view.to - view.from) * (right - left);
    const scaleY = ticks => value => bottom - (value - ticks[0]) / (ticks.at(-1) - ticks[0]) * (bottom - TOP);
    const priceY = scaleY(priceTicks), stockY = scaleY(stockTicks);
    const chart = svg('svg', {width, height: HEIGHT, viewBox: `0 0 ${width} ${HEIGHT}`, role: 'img', 'aria-label': t('subscription_history_chart')});
    const states = new Set();
    for (const {from, to, value, status} of stock) {
      if (value > 0) continue;
      const state = value === 0 ? 'sold-out' : status === 'in_stock' ? 'uncounted' : 'unknown'; states.add(state);
      // Sold out shades the whole height; a missing count only marks the baseline.
      const height = state === 'sold-out' ? bottom - TOP : STRIP;
      chart.append(svg('rect', {class: `history-band ${state}`, x: x(from), y: bottom - height, width: Math.max(1, x(to) - x(from)), height}));
    }
    for (let index = 0; index <= steps; index++) {
      const y = bottom - (bottom - TOP) * index / steps;
      chart.append(svg('line', {class: 'history-grid', x1: left, x2: right, y1: y, y2: y}));
      if (priceTicks.length) chart.append(svg('text', {class: 'history-axis', x: left - 8, y: y + 4, 'text-anchor': 'end'}, number(priceTicks[index])));
      if (stockTicks.length) chart.append(svg('text', {class: 'history-axis', x: right + 8, y: y + 4}, number(stockTicks[index])));
    }
    for (const {at, label, anchor} of timeTicks(view, right - left))
      chart.append(svg('text', {class: 'history-axis', x: x(at), y: HEIGHT - 6, 'text-anchor': anchor}, label));
    if (view.from <= series.start) chart.append(svg('line', {class: 'history-start', x1: left, x2: left, y1: TOP - 14, y2: bottom}),
      svg('text', {class: 'history-axis', x: left + 6, y: TOP - 10}, t('subscription_history_start')));
    if (stockTicks.length) chart.append(svg('path', {class: 'history-line stock', d: stepPath(stock, x, stockY)}));
    if (priceTicks.length) chart.append(svg('path', {class: 'history-line', d: stepPath(price, x, priceY)}));
    const crosshair = svg('line', {class: 'history-crosshair', y1: TOP, y2: bottom, visibility: 'hidden'});
    const markers = [
      {node: svg('circle', {class: 'history-dot stock', r: 4, visibility: 'hidden'}), y: point => stockTicks.length && stockValue(point) != null ? stockY(stockValue(point)) : null},
      {node: svg('circle', {class: 'history-dot', r: 4, visibility: 'hidden'}), y: point => priceTicks.length && point.price != null ? priceY(point.price * rate) : null}];
    chart.append(crosshair, ...markers.map(marker => marker.node));
    $('chart').replaceChildren(chart);
    $('price-title').replaceChildren(el('i', 'history-key'), t('subscription_history_price_axis', {currency: code}));
    $('stock-title').replaceChildren(...(stockTicks.length ? [el('i', 'history-key stock'), t('stock')] : []));
    const names = {'sold-out': 'out_of_stock', uncounted: 'subscription_history_stock_unknown', unknown: 'subscription_history_stock_missing'};
    $('legend').replaceChildren(...Object.keys(names).filter(state => states.has(state)).map(state => legendEntry(`history-swatch ${state}`, names[state])));
    charts.classList.toggle('zoomed', current.range !== null || view.to - view.from < series.end - series.start);
    plot = {crosshair, markers, x, left, right, at: offset => view.from + (offset - left) / (right - left) * (view.to - view.from)};
  }
  // `at` is where the reading is taken; the values are those in effect at that moment.
  function select(index, at) {
    const point = current?.points?.[index];
    if (!point || !plot) return;
    const {crosshair, markers, x} = plot, position = x(Math.min(current.view.to, Math.max(current.view.from, at)));
    crosshair.setAttribute('x1', position); crosshair.setAttribute('x2', position); crosshair.setAttribute('visibility', 'visible');
    for (const {node, y} of markers) {
      const height = y(point);
      node.setAttribute('visibility', height == null ? 'hidden' : 'visible');
      if (height != null) { node.setAttribute('cx', position); node.setAttribute('cy', height); }
    }
    if (active !== index || tooltip.hidden) {
      active = index;
      tooltip.replaceChildren(el('span', 'history-time', t('subscription_history_since', {time: when(point.at)})), priceText(point.price), stockBadge(point));
      tooltip.hidden = false;
    }
    // Beside the crosshair, on whichever side has room.
    const width = tooltip.offsetWidth, left = position + 12 + width <= charts.clientWidth ? position + 12 : position - 12 - width;
    tooltip.style.left = `${Math.max(0, left)}px`;
  }
  function deselect() {
    active = null; tooltip.hidden = true;
    plot?.crosshair.setAttribute('visibility', 'hidden');
    plot?.markers.forEach(({node}) => node.setAttribute('visibility', 'hidden'));
  }
  const offsetOf = event => event.clientX - $('chart').getBoundingClientRect().left;
  function inspect(event) {
    if (!plot) return;
    const at = plot.at(Math.min(plot.right, Math.max(plot.left, offsetOf(event))));
    select(pointAt(current.points, at), at);
  }
  function zoom(factor, at = (current.view.from + current.view.to) / 2) {
    const view = zoomWindow(current.series, current.view, at, factor);
    if (view.to - view.from !== current.view.to - current.view.from) setView(view, undefined);
  }

  function render() {
    if (!current) return;
    const {item, record, points, error} = current;
    $('name').textContent = item.name;
    $('card').replaceChildren(el('span', 'mono', item.card_number ?? ''), rarityBadge(item));
    $('loading').hidden = Boolean(points || error);
    $('error').textContent = error ? t(error) : '';
    $('retry').hidden = error !== 'subscription_history_failed';
    $('body').hidden = !points;
    if (!points) return;
    const notes = [points.length === 1 && 'subscription_history_unchanged', record.last_error && 'subscription_history_check_failed',
      currency().currency !== 'JPY' && 'subscription_history_rate'].filter(Boolean);
    $('notes').replaceChildren(...notes.map(key => el('p', 'field-hint', t(key))));
    renderSummary(points); renderRows(points);
    $('started').textContent = t('subscription_history_started', {time: when(points[0].at)});
    renderChart();
  }
  async function fetchPoints() {
    const opened = current;
    opened.controller?.abort();
    const controller = opened.controller = new AbortController();
    opened.error = ''; opened.points = null; render();
    const stale = () => opened !== current || controller.signal.aborted;
    try {
      const data = await load(opened.record, controller.signal);
      if (stale()) return;
      opened.points = data.points; opened.range = null;
      opened.series = historySeries(data.points, opened.record.checked_at);
      opened.view = {from: opened.series.start, to: opened.series.end};
    } catch (error) {
      if (stale()) return;
      opened.error = error.detail === 'subscription_not_found' ? 'subscription_history_missing' : 'subscription_history_failed';
    }
    render();
  }
  function reset() {
    current?.controller?.abort(); current = null; active = null; plot = null; drag = null; tooltip.hidden = true;
    for (const id of ['name', 'card', 'error', 'notes', 'summary', 'started', 'ranges', 'price-title', 'stock-title', 'chart', 'legend', 'rows']) $(id).replaceChildren();
  }
  function open(item, record) {
    reset(); current = {item, record};
    if (!dialog.open) dialog.showModal();
    fetchPoints();
  }
  function close() { reset(); dialog.close(); }

  $('close').addEventListener('click', close);
  $('retry').addEventListener('click', fetchPoints);
  dialog.addEventListener('close', () => { if (!dialog.open) reset(); });
  // Dragging moves a zoomed chart; otherwise the pointer reads values.
  charts.addEventListener('pointerdown', event => {
    if (!plot || event.button) return;
    inspect(event);
    if (charts.classList.contains('zoomed')) {
      drag = {id: event.pointerId, x: event.clientX, view: current.view, moved: false, perPixel: (current.view.to - current.view.from) / (plot.right - plot.left)};
      charts.setPointerCapture(event.pointerId);
    }
  });
  charts.addEventListener('pointermove', event => {
    if (!drag || drag.id !== event.pointerId) { inspect(event); return; }
    const distance = event.clientX - drag.x;
    if (!drag.moved && Math.abs(distance) < 4) return;
    drag.moved = true;
    const shift = distance * drag.perPixel;
    setView(clampWindow(current.series, drag.view.from - shift, drag.view.to - shift), current.range);
  });
  for (const name of ['pointerup', 'pointercancel']) charts.addEventListener(name, () => { drag = null; });
  // A lifted finger also "leaves"; keep the reading on screen then.
  charts.addEventListener('pointerleave', event => { if (event.pointerType === 'mouse' && !drag) deselect(); });
  // Plain scrolling still scrolls the dialog; Ctrl + wheel is also what a trackpad pinch sends.
  charts.addEventListener('wheel', event => {
    if (!plot || !(event.ctrlKey || event.metaKey)) return;
    event.preventDefault();
    zoom(Math.exp(Math.max(-100, Math.min(100, event.deltaY)) * .004), plot.at(Math.min(plot.right, Math.max(plot.left, offsetOf(event)))));
  }, {passive: false});
  charts.addEventListener('blur', deselect);
  function selectPoint(index) {
    const at = current.points[index].at, {from, to} = current.view;
    if (at < from || at > to) setView(clampWindow(current.series, at - (to - from) / 2, at + (to - from) / 2), current.range);
    select(index, at);
  }
  charts.addEventListener('keydown', event => {
    if (!plot || event.ctrlKey || event.metaKey || event.altKey) return;
    const last = current.points.length - 1, from = active ?? last + (event.key === 'ArrowLeft' ? 1 : 0);
    const next = {ArrowLeft: from - 1, ArrowRight: from + 1, Home: 0, End: last}[event.key];
    const factor = {'+': .5, '=': .5, '-': 2}[event.key];
    if (next === undefined && !factor) return;
    event.preventDefault();
    if (factor) zoom(factor, active === null ? undefined : Math.min(current.view.to, Math.max(current.view.from, current.points[active].at)));
    else selectPoint(Math.min(last, Math.max(0, next)));
  });
  let drawnWidth = 0;
  new ResizeObserver(() => {
    if (charts.clientWidth === drawnWidth) return;
    drawnWidth = charts.clientWidth; renderChart();
  }).observe(charts);
  return {open, close, render};
}
