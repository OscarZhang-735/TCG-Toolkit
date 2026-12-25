"""Small inline card previews for subscription emails."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO

import httpx
from PIL import Image, ImageDraw

from ..catalog.hobby_images import HOBBY_ORIGIN, IMAGE_TYPES


def _placeholder():
    image = Image.new('RGB', (192, 268), '#f4f4f4')
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((2, 2, 189, 265), radius=10, outline='#dddddd', width=3)
    draw.rounded_rectangle((66, 91, 126, 137), radius=6, outline='#999999', width=4)
    draw.ellipse((76, 101, 85, 110), fill='#999999')
    draw.line([(68, 130), (85, 117), (95, 125), (109, 109), (124, 124)], fill='#999999', width=4)
    draw.text((96, 162), 'No image', fill='#707070', anchor='mm', font_size=18)
    output = BytesIO()
    image.save(output, 'PNG')
    return output.getvalue()


PLACEHOLDER = _placeholder()
IMAGE_HOSTS = {'card.yuyu-tei.jp', 'cdn.yuyu-tei.jp', 'yuyu-tei.jp', 'www.hobbystation-single.jp',
               'www.cardmax.jp', 'makeshop-multi-images.akamaized.net'}


def _thumbnail(client, url):
    try:
        target = httpx.URL(url)
        if target.scheme != 'https' or target.host not in IMAGE_HOSTS or target.port or target.userinfo:
            return None
        headers = {'Referer': HOBBY_ORIGIN + '/'} if target.host == 'www.hobbystation-single.jp' else {}
        with client.stream('GET', target, headers=headers) as response:
            if response.status_code != 200 or response.headers.get('content-type', '').split(';')[0] not in IMAGE_TYPES:
                return None
            data = BytesIO()
            for chunk in response.iter_bytes():
                if data.tell() + len(chunk) > 10 * 1024 * 1024:
                    return None
                data.write(chunk)
        with Image.open(data, formats=('JPEG', 'PNG', 'WEBP', 'GIF')) as image:
            if image.width * image.height > 16_000_000:
                return None
            image.thumbnail((192, 268))
            output = BytesIO()
            image.convert('RGB').save(output, 'JPEG', quality=85)
            return output.getvalue()
    except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError, Image.DecompressionBombError, SyntaxError):
        return None


def card_previews(changes):
    urls = [item['after'].get('image_url') or item['before'].get('image_url') for item in changes]
    unique = list(dict.fromkeys(url for url in urls if url))
    with httpx.Client(timeout=5, trust_env=False) as client, ThreadPoolExecutor(max_workers=4) as pool:
        images = dict(zip(unique, pool.map(lambda url: _thumbnail(client, url), unique)))
    return [images.get(url) or PLACEHOLDER for url in urls]
