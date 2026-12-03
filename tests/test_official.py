import json
from copy import deepcopy
from functools import partial
from pathlib import Path

import httpx
import pytest
from bs4 import BeautifulSoup

from tcg_toolkit.catalog import official as official_routes
from tcg_toolkit.catalog.providers import official
from tcg_toolkit.catalog.providers.yuyutei import PMSearcher
from test_cards import client


def fixture(name):
    return (Path(__file__).parent / 'fixtures' / name).read_text(encoding='utf-8')


def test_lycee_printings():
    items = official.parse_lycee(fixture('official_lycee.html'))
    assert [(x['card_number'], x['rarity']) for x in items] == [('LO-1606-S', 'SP'), ('LO-1606', 'SR')]


def test_ws_versions():
    items = official.parse_ws(json.loads(fixture('official_ws.json')))
    assert [x['card_number'] for x in items] == ['BD/WE49-56', 'BD/WE49-56BDR', 'BD/WE49-56SP']
    assert [x['rarity'] for x in items] == ['N', 'BDR', 'SP']


def test_wsr_distinguishes_no_matches_from_an_incomplete_result():
    assert official.parse_ws({'total': 0, 'items': []}, 'WSR') == []
    for data in ({'items': []}, {'total': 1, 'items': []}):
        with pytest.raises(ValueError):
            official.parse_ws(data, 'WSR')


def test_wsr_api(client, monkeypatch):
    def get(self, url, *, params, **kwargs):
        assert url == 'https://ws-rose.com/manage/card-list-user/list'
        assert params['keyword'] == 'OS01/R01-047'
        return httpx.Response(200, json=json.loads(fixture('official_wsr.json')), request=httpx.Request('GET', url))

    monkeypatch.setattr(httpx.Client, 'get', get)
    response = client.request('GET', '/api/official/wsr/search?word=OS01/R01-047')
    assert response.status_code == 200
    result = response.json()
    assert result['total'] == 2
    assert [r['rarity'] for r in result['items']] == ['C', 'SR']
    assert result['items'][0]['game'] == 'WSR'
    assert result['items'][0]['image_url'] == 'https://ws-rose.com/wordpress/wp-content/images/cardlist/os01/r01/os01_r01_047.png'


@pytest.mark.parametrize('game', ['wsr', 'pm'])
def test_official_search_requires_login(client, game):
    client.headers.pop('Authorization')
    assert client.request('GET', f'/api/official/{game}/search?word=test').status_code == 401


def test_ws_unreadable_response(client, monkeypatch):
    def get(self, url, **kwargs):
        return httpx.Response(200, json={}, request=httpx.Request('GET', url))

    monkeypatch.setattr(httpx.Client, 'get', get)
    assert client.request('GET', '/api/official/ws/search?word=WE49-56').status_code == 502


def test_pm_yuyutei_search_and_exact_printings(monkeypatch):
    number = '01-011'
    first = fixture('pm_1.html')
    other_printing = BeautifulSoup(first, 'html.parser').select('.card-product')[2]
    other_printing.select_one('span.border').string = number
    second = (f'<main><div class="cards-list"><h3><span>SR</span></h3>{other_printing}</div>'
              '<ul class="pagination"><li aria-current="page">2</li>'
              '<li><a aria-label="Next" aria-disabled="true"></a></li></ul></main>')
    pages = []

    def respond(request):
        assert request.url.copy_with(query=None) == httpx.URL('https://yuyu-tei.jp/sell/pm/s/search')
        assert request.url.params['search_word'] == number
        page = int(request.url.params.get('page', '1'))
        pages.append(page)
        return httpx.Response(200, text={1: first, 2: second}[page])

    monkeypatch.setattr(PMSearcher, 'client_type', partial(httpx.Client, transport=httpx.MockTransport(respond)))
    items = official_routes.search_pm(number)['items']
    assert pages == [1]
    assert [item['card_number'] for item in items] == ['01-011a', '01-034a', '01-003', number]
    assert items[-1] == {
        'game': 'PM', 'card_number': number, 'name': '平沢 唯', 'rarity': 'SR',
        'image_url': 'https://card.yuyu-tei.jp/pm/100_140/kon/10018.jpg',
        'source_url': 'https://yuyu-tei.jp/sell/pm/card/kon/10018',
        'source': 'yuyutei', 'is_official': False,
    }
    pages.clear()
    exact = official_routes.search_pm(number, exact=True)['items']
    assert pages == [1, 2]
    assert [(row['card_number'], row['rarity'], row['source_url']) for row in exact] == [
        (number, 'SR', 'https://yuyu-tei.jp/sell/pm/card/kon/10018'),
        (number, 'SR', 'https://yuyu-tei.jp/sell/pm/card/kon/10005'),
    ]


@pytest.mark.parametrize('timeout,expected', [(False, (502, 'official_unavailable')), (True, (504, 'official_timeout'))])
def test_pm_yuyutei_errors(monkeypatch, timeout, expected):
    def respond(request):
        if timeout:
            raise httpx.ReadTimeout('Timed out', request=request)
        return httpx.Response(503)

    monkeypatch.setattr(PMSearcher, 'client_type', partial(httpx.Client, transport=httpx.MockTransport(respond)))
    with pytest.raises(official_routes.HTTPException) as exc:
        official_routes.search_pm('01-011')
    assert (exc.value.status_code, exc.value.detail) == expected


def test_pm_rejects_redirect_without_following(monkeypatch):
    requests = []

    def respond(request):
        requests.append(request.url)
        assert len(requests) == 1
        return httpx.Response(302, headers={'Location': 'https://other.example/'})

    monkeypatch.setenv('TCG_SEARCH_PROXY_URL', '')
    monkeypatch.setattr(httpx, 'HTTPTransport', lambda: httpx.MockTransport(respond))
    with pytest.raises(official_routes.HTTPException) as exc:
        official_routes.search_pm('01-011')
    assert (exc.value.status_code, exc.value.detail) == (502, 'official_unavailable')
    assert requests == [httpx.URL('https://yuyu-tei.jp/sell/pm/s/search?search_word=01-011')]


@pytest.mark.parametrize('parse,file,number,game,name,rarity', [
    (official.parse_sev, 'official_sev.html', 'CP04-021', 'SEV', 'クリスティーナ', 'LG'),
    (official.parse_sev_en, 'official_sev_en.html', 'CP04-021EN', 'SEV EN', 'Christina', 'L'),
])
def test_sev_exact_printing(parse, file, number, game, name, rarity):
    html = fixture(file)
    [card] = parse(html, number)
    assert (card['game'], card['name'], card['rarity']) == (game, name, rarity)
    assert parse(html, 'CP04-022') == []


def test_ws_en_real_results():
    result = official.parse_ws_en(fixture('official_ws_en.html'))
    assert result['total'] == 97 and len(result['items']) == 5
    first = result['items'][0]
    assert (first['game'], first['card_number'], first['name'], first['rarity']) == (
        'WS EN', 'BD/WE34-E01', '"Astral Harmony" Nanami Hiromachi', 'RR')


def test_wsr_exact_printing_after_first_five_prefix_matches(monkeypatch):
    data = json.loads(fixture('official_wsr.json'))
    exact = data['items'][0]
    number = exact['card_number']
    variants = [number + suffix for suffix in ('S', 'SP', 'SSP', 'SEC', 'OFR')]
    data['items'] = [{**exact, 'card_number': variant} for variant in variants] + [exact]
    data['total'] = len(data['items'])

    def get(self, url, *, params):
        assert url == official.WSR_SEARCH
        return httpx.Response(200, json=data, request=httpx.Request('GET', url))

    monkeypatch.setattr(httpx.Client, 'get', get)
    result = official_routes.search_wsr(number)
    assert result['total'] == 6
    assert [item['card_number'] for item in result['items']] == [number, *variants[:4]]


def test_ws_en_exact_printing_after_first_five_prefix_matches(monkeypatch):
    number = 'BD/WE34-E01'
    page = BeautifulSoup(fixture('official_ws_en.html'), 'html.parser')
    exact = page.select_one('a[href*="?cardno="]')
    variants = [number + suffix for suffix in ('S', 'SP', 'SSP', 'SEC', 'OFR')]
    for variant in variants:
        card = deepcopy(exact)
        card['href'] = card['href'].replace('cardno=' + number, 'cardno=' + variant)
        exact.insert_before(card)
    page.select_one('.c-search__results-item span').string = '10'

    def get(self, url, *, params):
        assert url == official.WS_EN_SEARCH
        assert params == {'keyword': number}
        return httpx.Response(200, text=str(page), request=httpx.Request('GET', url))

    monkeypatch.setattr(httpx.Client, 'get', get)
    result = official_routes.search_ws_en(number)
    assert [item['card_number'] for item in result['items']] == [number, *variants[:4]]


def test_purchase_ws_en_exact_printings_from_later_page(monkeypatch):
    number = 'BD/WE34-E01'
    first = BeautifulSoup(fixture('official_ws_en.html'), 'html.parser')
    links = first.select('a[href*="?cardno="]')
    first.select_one('.c-search__results-item span').string = str(len(links) + 1)
    second = str(links[0])

    def get(self, url, *, params):
        if url == official.WS_EN_SEARCH:
            content = str(first)
        else:
            assert url.endswith('/cardlist/cardsearch_ex')
            assert params == {'keyword': number, 'view': 'text', 'page': 2}
            content = second
        return httpx.Response(200, text=content, request=httpx.Request('GET', url))

    monkeypatch.setattr(httpx.Client, 'get', get)
    assert [row['card_number'] for row in official_routes.search_ws_en(number, exact=True)['items']] == [number, number]


@pytest.mark.parametrize('search,file,endpoint', [
    (official_routes.search_ws, 'official_ws.json', official.WS_SEARCH),
    (official_routes.search_wsr, 'official_wsr.json', official.WSR_SEARCH),
])
def test_purchase_requires_every_json_page_even_after_one_exact_match(monkeypatch, search, file, endpoint):
    first = json.loads(fixture(file))
    number = first['items'][0]['card_number']
    total = len(first['items']) + 1
    pages = {1: {**first, 'total': total}, 2: {**first, 'items': first['items'][:1], 'total': total, 'page': 2}}

    def get(self, url, *, params):
        assert url == endpoint and params['keyword'] == number
        return httpx.Response(200, json=pages[params.get('page', 1)], request=httpx.Request('GET', url))
    monkeypatch.setattr(httpx.Client, 'get', get)
    assert [row['card_number'] for row in search(number, exact=True)['items']] == [number, number]
    second = pages[2]
    for invalid in ({'items': []}, {'total': total + 1}):
        pages[2] = {**second, **invalid}
        with pytest.raises(official_routes.HTTPException) as exc:
            search(number, exact=True)
        assert exc.value.status_code == 502


def test_purchase_lycee_printings_across_pages(monkeypatch):
    number = 'LO-1606'
    first = fixture('official_lycee.html')
    second = BeautifulSoup(first, 'html.parser')
    for row in second.select('tr')[:-1]:
        row.decompose()

    def get(self, url, *, params):
        if 'page' in params:
            assert params['page'] == 2
            content = str(second)
        else:
            content = first + '<div id="pagemenu"><button name="page" value="2">2</button></div>'
        return httpx.Response(200, text=content, request=httpx.Request('GET', url))

    monkeypatch.setattr(httpx.Client, 'get', get)
    items = official_routes.search(number, exact=True)['items']
    assert [item['card_number'] for item in items] == [number, number]
