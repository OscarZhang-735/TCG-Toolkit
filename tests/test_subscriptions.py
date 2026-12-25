from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from threading import Event
from types import SimpleNamespace

from tcg_toolkit.catalog.errors import ProductSourceError
from bs4 import BeautifulSoup
import httpx
from PIL import Image
from tcg_toolkit.subscriptions import previews
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import event, func, select

from auth_helpers import register_user
from tcg_toolkit.persistence.models import Favorite, Subscription, SubscriptionEmail, SubscriptionRun, User
from tcg_toolkit.subscriptions import service as api
from tcg_toolkit.subscriptions.messages import digest_message
from tcg_toolkit.subscriptions.worker import SubscriptionWorker
from tcg_toolkit.web import app

# Subscription workers share a database-wide advisory lock.
pytestmark = pytest.mark.serial

ORIGIN = 'https://testserver'
NOW = 1_800_000_000
URL = 'https://yuyu-tei.jp/sell/wsr/card/OS01/10240'


def snapshot(url=URL, price=100, quantity=5):
    return dict(game='wsr', name='<Card & name>', card_number='ABC-001', rarity='R',
                image_url=None, price=price, currency='JPY', stock_quantity=quantity,
                stock_status='in_stock' if quantity else 'out_of_stock', stock_text=str(quantity),
                product_url=url)


def test_digest_previews_and_placeholder(monkeypatch):
    hs = 'https://www.hobbystation-single.jp/html/upload/save_image/ws/card.jpg'
    cm = 'https://makeshop-multi-images.akamaized.net/cardmax/itemimages/card.jpg'
    image = BytesIO()
    Image.new('RGB', (400, 560), 'blue').save(image, 'JPEG')

    def respond(request):
        if str(request.url) == hs:
            assert request.headers['Referer'] == 'https://www.hobbystation-single.jp/'
        elif request.url.path == '/timeout.jpg':
            raise httpx.ReadTimeout('timeout')
        elif request.url.path == '/broken.jpg':
            return httpx.Response(200, headers={'Content-Type': 'image/jpeg'}, content=b'broken')
        else:
            assert str(request.url) == cm
        return httpx.Response(200, headers={'Content-Type': 'image/jpeg'}, content=image.getvalue())

    client = httpx.Client(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(previews.httpx, 'Client', lambda **kwargs: client)
    urls = [(None, hs), (cm, None), (None, None), (None, 'javascript:void(0)'),
            (None, 'https://card.yuyu-tei.jp/timeout.jpg'), (None, 'https://card.yuyu-tei.jp/broken.jpg')]
    changes = [dict(before=dict(snapshot(), image_url=old),
                    after=dict(snapshot(price=80), image_url=new), checked_at=NOW) for old, new in urls]
    message = digest_message('user@example.com', 'test', '2027-01-01', changes)
    soup = BeautifulSoup(message.get_body(('html',)).get_content(), 'html.parser')
    images = {'cid:' + part['Content-ID'][1:-1]: part.get_content()
              for part in message.walk() if part.get_content_maintype() == 'image'}
    assert len(images) == 2
    titles = soup.find_all('a', string='<Card & name>')
    assert len(titles) == len(urls)
    for index, title in enumerate(titles):
        preview = title.parent.find_previous_sibling('td')
        assert preview.a['href'] == URL
        assert preview.img['alt'] == title.string
        data = images[preview.img['src']]
        if index < 2:
            assert Image.open(BytesIO(data)).format == 'JPEG'
            assert Image.open(BytesIO(data)).width <= 192
        else:
            assert data == previews.PLACEHOLDER
    assert 'cid:' not in message.get_body(('plain',)).get_content()


class Mailer:
    def __init__(self):
        self.messages = []
        self.error = None

    def send_message(self, message):
        if self.error:
            raise self.error
        self.messages.append(message)


@pytest.fixture
def client(postgres_schema, monkeypatch):
    monkeypatch.setenv('TCG_TRUSTED_ORIGINS', ORIGIN)
    monkeypatch.setattr(api, 'time', SimpleNamespace(time=lambda: NOW - 86400))
    monkeypatch.setattr(api, 'fetch_product_snapshot', lambda game, url: snapshot(url))
    with TestClient(app, base_url=ORIGIN, headers={'Origin': ORIGIN}) as client:
        login(client, 'alice')
        yield client


def login(client, username):
    response = register_user(client, username)
    assert response.status_code == 201
    client.headers['Authorization'] = 'Bearer ' + response.json()['token']
    return response.json()['user']['id']


def add(client, url=URL, interval_hours=None):
    if interval_hours is not None:
        assert client.put('/api/subscriptions/settings', json={'interval_hours': interval_hours}).status_code == 200
    response = client.post('/api/subscriptions', json=dict(game='wsr', product_url=url))
    assert response.status_code == 200, response.text
    return response.json()


def favorite(client, item=None):
    response = client.post('/api/favorites', json=item or snapshot())
    assert response.status_code == 200, response.text
    return response.json()


def emails():
    with app.state.database.session() as db:
        return db.scalars(select(SubscriptionEmail).order_by(SubscriptionEmail.created_at)).all()


def worker(fetcher=None, now=None):
    return SubscriptionWorker(app.state.database, fetcher=fetcher or (lambda game, url: snapshot(url)),
                              mailer=Mailer(), clock=lambda: now[0] if now else NOW)


def test_history_only_includes_current_users_active_subscription(client):
    saved = add(client)
    path = '/api/subscriptions/' + saved['id']
    assert worker(lambda game, url: snapshot(url, 90)).check_due()
    alice = client.headers.pop('Authorization')
    assert client.get(path + '/history').status_code == 401
    login(client, 'bob')
    response = client.get(path + '/history')
    assert response.status_code == 404
    assert response.json()['detail'] == 'subscription_not_found'
    client.headers['Authorization'] = alice
    assert client.request('DELETE', path, json={}).status_code == 204
    assert client.get(path + '/history').status_code == 404
    fresh = add(client)
    assert worker(now=[NOW + 86400]).check_due()
    response = client.get(f"/api/subscriptions/{fresh['id']}/history")
    assert response.headers['cache-control'] == 'no-store'
    assert response.json() == dict(subscription_id=fresh['id'], points=[
        dict(at=fresh['created_at'], price=100, currency='JPY', stock_quantity=5, stock_status='in_stock')])


def test_history_reconstructs_changes_across_batches_and_delivery_states(client):
    saved = add(client)
    add(client, URL.replace('10240', '10241'))
    now = [NOW]
    item = snapshot(price=90)
    service = worker(lambda game, url: item.copy() if url == URL else snapshot(url, 42), now)
    for state, quantity, status in [('sent', 5, 'in_stock'), ('failed', None, 'in_stock'),
                                    ('cancelled', None, 'out_of_stock'), ('pending', 0, 'out_of_stock')]:
        item.update(stock_quantity=quantity, stock_status=status)
        assert service.check_due()
        with app.state.database.session() as db:
            db.scalar(select(SubscriptionEmail).where(SubscriptionEmail.created_at == now[0])).state = state
        now[0] += 86400
    assert service.check_due()  # Unchanged.
    response = client.get(f"/api/subscriptions/{saved['id']}/history")
    assert response.json() == dict(subscription_id=saved['id'], points=[
        dict(at=saved['created_at'], price=100, currency='JPY', stock_quantity=5, stock_status='in_stock'),
        dict(at=NOW, price=90, currency='JPY', stock_quantity=5, stock_status='in_stock'),
        dict(at=NOW + 86400, price=90, currency='JPY', stock_quantity=None, stock_status='in_stock'),
        dict(at=NOW + 172800, price=90, currency='JPY', stock_quantity=None, stock_status='out_of_stock'),
        dict(at=NOW + 259200, price=90, currency='JPY', stock_quantity=0, stock_status='out_of_stock')])


def test_subscription_idempotency_normalization_and_isolation(client, monkeypatch):
    saved = add(client, URL + '/')
    assert saved['item']['product_url'] == URL
    assert saved['item']['price'] == 100
    assert saved['checked_at'] is not None
    monkeypatch.setattr(api, 'fetch_product_snapshot', lambda *args: pytest.fail('duplicate fetch'))
    assert add(client) == saved
    response = client.get('/api/subscriptions')
    assert response.json()['items'] == [saved]
    assert response.headers['cache-control'] == 'no-store'
    token = client.headers['Authorization']
    login(client, 'bob')
    assert client.get('/api/subscriptions').json()['items'] == []
    path = '/api/subscriptions/' + saved['id']
    assert client.request('DELETE', path, json={}).status_code == 404
    client.headers['Authorization'] = token
    assert client.request('DELETE', path, json={}).status_code == 204
    assert client.get('/api/subscriptions').json()['items'] == []


def test_unfavorite_removes_only_the_matching_users_subscription(client):
    favorite = client.post('/api/favorites', json=snapshot(URL + '/'))
    assert favorite.status_code == 200
    add(client)
    unrelated = add(client, URL.replace('10240', '10241'))
    alice = client.headers['Authorization']
    login(client, 'bob')
    bobs_subscription = add(client)
    bob = client.headers['Authorization']

    path = '/api/favorites/' + favorite.json()['id']
    assert client.request('DELETE', path, json={}).status_code == 404
    client.headers['Authorization'] = alice
    assert client.request('DELETE', path, json={}).status_code == 204
    assert client.get('/api/favorites').json()['items'] == []
    assert client.get('/api/subscriptions').json()['items'] == [unrelated]
    client.headers['Authorization'] = bob
    assert client.get('/api/subscriptions').json()['items'] == [bobs_subscription]


def test_guards_and_verified_email_required(client):
    body = dict(game='wsr', product_url=URL)
    assert client.post('/api/subscriptions', json=body, headers={'Origin': 'https://evil.example'}).status_code == 403
    assert client.post('/api/subscriptions', content='{}', headers={'Content-Type': 'text/plain'}).status_code == 415
    with app.state.database.session() as db:
        db.scalar(select(User).where(User.username == 'alice')).email_verified_at = None
    assert client.post('/api/subscriptions', json=body).json()['detail'] == 'verified_email_required'
    client.headers.pop('Authorization')
    for response in (client.get('/api/subscriptions'), client.post('/api/subscriptions', json=body),
                     client.request('DELETE', '/api/subscriptions/anything', json={})):
        assert response.status_code == 401
        assert response.headers['cache-control'] == 'no-store'


@pytest.mark.parametrize('price,quantity', [(90, 5), (100, 0)])
def test_changes_are_queued_once_and_sent_once(client, price, quantity):
    add(client)
    service = worker(lambda game, url: snapshot(url, price, quantity))
    assert service.check_due()
    assert not service.check_due()
    assert len(emails()) == 1
    change = json.loads(emails()[0].changes)[0]
    assert change['before']['price'] == 100 and change['after']['price'] == price
    assert change['before']['stock_quantity'] == 5 and change['after']['stock_quantity'] == quantity
    service.deliver_due()
    service.deliver_due()
    assert len(service.mailer.messages) == 1
    assert emails()[0].state == 'sent'
    message = service.mailer.messages[0]
    assert message['To'] == 'alice@example.com'
    plain = message.get_body(preferencelist=('plain',)).get_content()
    assert URL in plain and '<Card & name> · R · ABC-001' in plain and '/#favorites' in plain
    assert '&lt;Card &amp; name&gt;' in message.get_body(preferencelist=('html',)).get_content()


def test_unchanged_is_silent_and_restock_is_not(client):
    saved = add(client)
    service = worker()
    service.check_due()
    service.deliver_due()
    assert emails() == [] and service.mailer.messages == []
    with app.state.database.session() as db:
        db.get(Subscription, saved['id']).snapshot = json.dumps(snapshot(quantity=0))
    service.clock = lambda: NOW + 86400
    service.check_due()
    assert json.loads(emails()[0].changes)[0]['before']['stock_status'] == 'out_of_stock'


def test_storefront_checks_refresh_favorites_and_send_one_mixed_digest(client, monkeypatch):
    urls = ['https://www.hobbystation-single.jp/ws/product/detail/387566',
            'https://www.cardmax.jp/shopdetail/000000160917']
    def offer(url, price):
        return {**snapshot(url, price), 'game': 'ws', 'rarity': None, 'stock_status': 'in_stock',
                'stock_quantity': None, 'stock_text': '在庫あり'}

    monkeypatch.setattr(api, 'fetch_product_snapshot', lambda game, url: offer(url, 100))
    for url in urls:
        favorite(client, {**snapshot(url), 'game': 'ws'})
        assert client.post('/api/subscriptions', json={'game': 'ws', 'product_url': url}).status_code == 200

    service = worker(lambda game, url: offer(url, 90))
    assert service.check_due()
    favorites = client.get('/api/favorites').json()['items']
    assert all(f['item']['price'] == 90 and f['item']['rarity'] == 'R' and f['refreshed_at'] == NOW
               for f in favorites)
    service.deliver_due()
    message, = service.mailer.messages
    html = message.get_body(preferencelist=('html',)).get_content()
    plain = message.get_body(preferencelist=('plain',)).get_content()
    assert all(url in html and url in plain for url in urls)
    assert 'View on Hobby Station' in html and 'View on Card Max' in html
    assert '有货 In stock' in html and '有货 In stock → 有货 In stock' in plain


@pytest.mark.parametrize('failure', ['product_timeout', 'unknown'])
def test_source_failure_preserves_baseline_and_other_cards_continue(client, failure):
    failed_favorite = favorite(client)
    other_favorite = favorite(client, snapshot(URL + '1'))
    saved = add(client)
    add(client, URL + '1')
    def fetch(game, url):
        if url != URL:
            return snapshot(url, price=200)
        if failure == 'unknown':
            return {**snapshot(url), 'stock_quantity': None, 'stock_status': 'unknown'}
        raise ProductSourceError(failure)
    service = worker(fetch)
    service.check_due()
    with app.state.database.session() as db:
        row = db.get(Subscription, saved['id'])
        assert row.snapshot == json.dumps(saved['item'])
        assert row.last_error and row.checked_at == NOW
    history = client.get(f"/api/subscriptions/{saved['id']}/history").json()
    assert [point['at'] for point in history['points']] == [saved['created_at']]
    assert len(json.loads(emails()[0].changes)) == 1
    assert client.get('/api/favorites').json()['items'] == [
        {**other_favorite, 'item': snapshot(URL + '1', price=200), 'refreshed_at': NOW},
        failed_favorite,
    ]
    service.fetcher = lambda game, url: snapshot(url, price=200)
    service.clock = lambda: NOW + 86400
    service.check_due()
    assert len(emails()) == 2
    with app.state.database.session() as db:
        assert db.get(Subscription, saved['id']).last_error is None
        refreshed = db.get(Favorite, failed_favorite['id'])
        assert json.loads(refreshed.snapshot) == snapshot(price=200)
        assert refreshed.refreshed_at == NOW + 86400


def test_retry_after_restart_retains_original_change(client):
    add(client)
    now = [NOW]
    service = worker(lambda game, url: snapshot(url, price=200), now=now)
    service.check_due()
    service.mailer.error = OSError('offline')
    service.deliver_due()
    now[0] += 60
    restarted = worker(now=now)
    restarted.deliver_due()
    assert emails()[0].state == 'sent'
    assert '100 → 200 JPY' in restarted.mailer.messages[0].get_body(preferencelist=('plain',)).get_content()


def test_atomic_snapshot_and_outbox_on_database_failure(client):
    saved_favorite = favorite(client)
    saved = add(client)
    service = worker(lambda game, url: snapshot(url, price=200))
    def fail_insert(mapper, connection, target):
        raise RuntimeError('outbox unavailable')
    event.listen(SubscriptionEmail, 'before_insert', fail_insert)
    try:
        with pytest.raises(RuntimeError, match='outbox unavailable'):
            service.check_due()
    finally:
        event.remove(SubscriptionEmail, 'before_insert', fail_insert)
    with app.state.database.session() as db:
        assert json.loads(db.get(Subscription, saved['id']).snapshot)['price'] == 100
        assert db.scalar(select(SubscriptionRun)).state == 'failed'
        assert db.scalar(select(func.count()).select_from(SubscriptionEmail)) == 0
    assert client.get('/api/favorites').json()['items'] == [saved_favorite]
    assert service.check_due()
    assert len(emails()) == 1
    assert client.get('/api/favorites').json()['items'] == [
        {**saved_favorite, 'item': snapshot(price=200), 'refreshed_at': NOW},
    ]


def test_concurrent_workers_do_not_repeat_checks_or_mail(client):
    add(client)
    entered, release = Event(), Event()
    def fetch(game, url):
        entered.set()
        assert release.wait(10)
        return snapshot(url, price=200)
    first, second = worker(fetch), worker()
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(first.check_due)
        try:
            assert entered.wait(10)
            assert not second.check_due()
        finally:
            release.set()
        assert running.result()
    entered.clear()
    release.clear()
    class BlockingMailer(Mailer):
        def send_message(self, message):
            entered.set()
            assert release.wait(10)
            super().send_message(message)
    first.mailer = BlockingMailer()
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(first.deliver_due)
        try:
            assert entered.wait(10)
            second.deliver_due()
            assert second.mailer.messages == []
        finally:
            release.set()
        running.result()
    assert len(first.mailer.messages) == 1 and emails()[0].attempts == 1
