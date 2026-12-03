// Inventory lookup sources for card entry and purchase-history import.
export function lookupSource(game, word, page = 1) {
  const name = game.trim().toLowerCase();
  const code = name === 'chaostcg' ? 'chaos' : name.replace(' ', '_');
  if (code === 'pm' || code === 'chaos') return {
    marketplace: true, game: code === 'pm' ? 'PM' : 'ChaosTCG',
    url: `/api/search?game=${code}&page=${page}&keyword=${encodeURIComponent(word)}`
  };
  if (['lycee', 'ws', 'wsr', 'sev', 'sev_en', 'ws_en'].includes(code)) return {
    marketplace: false, url: '/api/official/' + code + '/search?word=' + encodeURIComponent(word)
  };
  return null;
}
export function lookupItems(source, items) {
  return source.marketplace ? items.map(item => ({game: source.game, card_number: item.card_number,
    name: item.name, rarity: item.rarity || '', image_url: item.image_url,
    source: 'yuyutei', is_official: false})) : items;
}
