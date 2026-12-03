"""Fill missing merchant rarities from the official catalog for the same printing."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import httpx

from ..models import Game, SearchSource
from .official import (LYCEE_SEARCH, SEV_DETAIL, WS_SEARCH, WSR_SEARCH,
                       parse_lycee, parse_sev, parse_ws)


def ws_catalog_search(game, keyword, timeout):
    url = WSR_SEARCH if game == Game.WSR else WS_SEARCH
    response = httpx.get(url, params={'keyword': keyword}, follow_redirects=True, timeout=timeout)
    response.raise_for_status()
    data = response.json()
    cards = parse_ws(data, game.upper())
    return cards, int(data.get('total', len(cards)))


def fill_rarities(page, game, timeout):
    if game in (Game.PM, Game.CHAOS):
        return page
    empty = (None, '', '-', '－', '—')
    keys = list(dict.fromkeys(item.card_number for item in page.items if item.rarity in empty))
    if not keys:
        return page

    def get(url, **params):
        response = httpx.get(url, params=params, follow_redirects=True, timeout=min(timeout, 5))
        response.raise_for_status()
        return response

    def lookup(number):
        # HS uses the shop prefix in place of the official series (e.g. WR-R01-001).
        prefix = {Game.WS: 'WS-', Game.WSR: 'WR-'}.get(game)
        short = bool(prefix and page.source == SearchSource.HOBBYSTATION and number.startswith(prefix))
        key = number[len(prefix):] if short else number
        try:
            if game in (Game.WS, Game.WSR):
                cards, total = ws_catalog_search(game, key, min(timeout, 5))
            elif game == Game.SEV:
                cards = parse_sev(get(SEV_DETAIL, cardno=key).text, key)
            else:
                cards = parse_lycee(get(LYCEE_SEARCH, word=key).text)
            if short and '/' not in key:
                if total != len(cards):
                    return None
                matches = [c for c in cards if c['card_number'].partition('/')[2] == key]
            else:
                matches = [c for c in cards if c['card_number'] == key]
            if len(matches) == 1:
                return matches[0]['rarity']
        except (httpx.HTTPError, ValueError, TypeError):
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        found = dict(zip(keys, pool.map(lookup, keys)))
    return replace(page, items=[replace(item, rarity=found[item.card_number] or item.rarity)
                                if item.rarity in empty else item for item in page.items])
