import {readFile} from 'node:fs/promises';
import test from 'node:test';
import assert from 'node:assert/strict';
const source = await readFile(new URL('../src/tcg_toolkit/static/subscriptions/subscription-history.js', import.meta.url), 'utf8');
const {historySeries, historyRows, priceSummary, niceTicks, alignedTicks, pointAt, clampWindow, zoomWindow, visibleSpans, MIN_WINDOW} = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`);
const point = (at, price, stock_quantity = null, stock_status = 'in_stock') => ({at, price, currency: 'JPY', stock_quantity, stock_status});

test('values hold until the next change and the last one until the last check', () => {
  const series = historySeries([point(0, 100, 5), point(10000, 90, 2)], 50000);
  assert.deepEqual(series.price, [{from: 0, to: 10000, value: 100}, {from: 10000, to: 50000, value: 90}]);
  assert.deepEqual(series.stock.map(({from, to, value}) => [from, to, value]), [[0, 10000, 5], [10000, 50000, 2]]);
  assert.equal(series.end, 50000); assert.equal(series.counted, true);
  // A list loaded before the newest change must not cut that change off.
  assert.equal(historySeries([point(0, 100), point(10000, 90)], 5000).end, 10000);
});

test('a single point still spans some time', () => {
  const series = historySeries([point(1000, 100, 1)], 1000);
  assert.ok(series.end > series.start); assert.equal(series.price.length, 1);
});

test('unknown stock is not zero, sold out without a number is', () => {
  const series = historySeries([point(0, 1, 3), point(10, 1), point(20, 1, null, 'out_of_stock'), point(30, 1, 0, 'out_of_stock'), point(40, 1, null, 'unknown')], 9000);
  assert.deepEqual(series.stock.map(({value, status, from, to}) => [value, status, from, to]),
    [[3, 'in_stock', 0, 10], [null, 'in_stock', 10, 20], [0, 'out_of_stock', 20, 40], [null, 'unknown', 40, 9000]]);
});

test('without any real count the stock axis is dropped', () => {
  assert.equal(historySeries([point(0, 1), point(10, 1, null, 'out_of_stock')]).counted, false);
});

test('rows are newest first with the price difference', () => {
  const rows = historyRows([point(0, 100), point(1, 120), point(2, 120, 0, 'out_of_stock'), point(3, 90)]);
  assert.deepEqual(rows.map(row => [row.at, row.delta, row.initial]), [[3, -30, false], [2, 0, false], [1, 20, false], [0, null, true]]);
  assert.deepEqual(priceSummary([point(0, 100), point(1, 120), point(2, 90)]), {current: 90, low: 90, high: 120});
});

test('ticks are round, increasing and enclose the data', () => {
  assert.deepEqual(niceTicks(0, 5, {integer: true, zero: true}), [0, 2, 4, 6]);
  assert.deepEqual(niceTicks(0, 1, {integer: true, zero: true}), [0, 1]);
  for (const [min, max, options] of [[100, 100, {integer: true}], [0, 0, {integer: true}], [90, 120, {integer: true}], [.65, .65, {}], [1, 2, {integer: true}], [9800, 128000, {integer: true}]]) {
    const ticks = niceTicks(min, max, options);
    assert.ok(ticks.length >= 2 && ticks.length <= 7, String(ticks)); assert.ok(ticks[0] >= 0 && ticks[0] <= min && ticks.at(-1) >= max, String(ticks));
    ticks.slice(1).forEach((tick, index) => assert.ok(tick > ticks[index]));
    if (options.integer) assert.ok(ticks.every(Number.isInteger));
  }
});

test('a reading uses the values in effect at that moment', () => {
  const points = [point(0, 1), point(100, 1), point(200, 1)];
  assert.deepEqual([-5, 40, 99, 100, 900].map(at => pointAt(points, at)), [0, 0, 0, 1, 2]);
});

test('stock ticks start at zero, are whole and match the price axis steps', () => {
  assert.deepEqual(alignedTicks(5, 4), [0, 2, 4, 6, 8]); assert.deepEqual(alignedTicks(0, 3), [0, 1, 2, 3]);
  for (const max of [1, 7, 12, 99, 1234]) for (const steps of [1, 2, 3, 4, 5, 6]) {
    const ticks = alignedTicks(max, steps);
    assert.equal(ticks.length, steps + 1); assert.ok(ticks.at(-1) >= max && ticks.every(Number.isInteger));
  }
});

test('windows stay inside the record and keep their length', () => {
  const day = 86400, all = {start: 0, end: 30 * day};
  assert.deepEqual(clampWindow(all, 23 * day, 30 * day), {from: 23 * day, to: 30 * day});
  assert.deepEqual(clampWindow(all, -5 * day, 2 * day), {from: 0, to: 7 * day});
  assert.deepEqual(clampWindow(all, 28 * day, 35 * day), {from: 23 * day, to: 30 * day});
  assert.deepEqual(clampWindow(all, -day, 99 * day), {from: 0, to: 30 * day});
  assert.deepEqual(clampWindow({start: 0, end: 3600}, 0, 60), {from: 0, to: 3600});
  assert.deepEqual(zoomWindow(all, {from: 0, to: 20 * day}, 5 * day, .5), {from: 2.5 * day, to: 12.5 * day});
  const closest = zoomWindow(all, {from: 0, to: day}, day / 2, .001); assert.equal(closest.to - closest.from, MIN_WINDOW);
  assert.deepEqual(zoomWindow(all, {from: 5 * day, to: 25 * day}, 6 * day, 9), {from: 0, to: 30 * day});
});

test('a window inside an unchanged period still shows its value', () => {
  const {price} = historySeries([point(0, 100), point(100000, 90)], 200000);
  assert.deepEqual(visibleSpans(price, {from: 20000, to: 50000}), [{from: 20000, to: 50000, value: 100}]);
  assert.deepEqual(visibleSpans(price, {from: 100000, to: 150000}), [{from: 100000, to: 150000, value: 90}]);
});
