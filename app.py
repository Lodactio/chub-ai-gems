# app.py

import os
import hmac
import math
import time
import logging
import statistics
import threading
import requests
from xml.sax.saxutils import escape as xml_escape
from functools import wraps
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from flask import Flask, render_template, request, jsonify, Response
from datetime import datetime, timezone
from discovery import Catalog, Refresher, conversion_confidence, matches, public
from search_queue import Blocked, Busy, Scheduler, UpstreamGate, setting

# ─── Tunable constants ───
# Keep operational and display settings here. Durations include their units.
# HTTP status codes, zero defaults, indexing, calendar dates, and CSS styling
# stay at their use sites because they are protocol/structural values or data.

# Rate limiting (per client IP)
RATE_LIMIT_MAX = 10
RATE_LIMIT_WINDOW = 60  # seconds

# Scoring: Bayesian smoothing and minimum normalization denominators
C_DEPTH = 20.0
PRIOR_DEPTH = 12.0
C_CONV = 20.0
PRIOR_CONV = 0.05
DEPTH_MULT_GEM = 1.0 # Gem scoring weight Depth for tweaking the gem score itself
CONV_MULT_GEM = 1.0 # Gem scoring weight Conv for tweaking the gem score itself
DEPTH_CAP_GEM = 75.0 # gem scoring only, after ~75 depth the the contribution to scoring is essentially noise
MIN_MEDIAN_DEPTH = 0.001
MIN_MEDIAN_CONVERSION = 0.0001

# API fetching and concurrency
PAGES_PER_SORT = 12
API_PER_PAGE = 200
API_CONNECT_TIMEOUT_SECONDS = 10
SEARCH_READ_TIMEOUT_SECONDS = 45
SHOWCASE_READ_TIMEOUT_SECONDS = 30
SEARCH_FETCH_WORKERS = 8
SHOWCASE_FETCH_WORKERS = 10
SHOWCASE_FETCH_LIMIT = 60
SHOWCASE_MIN_CHATS = 5
SHOWCASE_MIN_MESSAGES = 20
SHOWCASE_CARDS_PER_TOPIC = 10
AUTHOR_MIN_CARDS = 4  # catalog cards an author needs for the Authors row
AUTHOR_EXCLUDED = {'anonymous'}

# Caching
SHOWCASE_CACHE_TTL = 86400  # 24 hours, in seconds
SHOWCASE_RETRY_SECONDS = 300  # retry a showcase refresh this soon when any topic failed
SEARCH_CACHE_TTL = 86400  # 24 hours, in seconds
SEARCH_CACHE_MAX = 400  # entries aka full searches, caches X max individual searches
SEARCH_CACHE_STALE_TTL_MULTIPLIER = 2
DISCOVERY_CATALOG_ROW = "catalog"  # full search that seeds the catalog-wide rows

# Request validation and RSS
QUERY_MAX_LENGTH = 200
TOPICS_MAX_LENGTH = 500
EXCLUDE_TAGS_MAX_LENGTH = 500
MAX_COUNT_FILTER = 999999
MAX_CARD_AGE_DAYS = 36500
USERNAME_MAX_LENGTH = 100
RSS_MIN_GEM_SCORE = 0
RSS_MAX_ITEMS = 50
RSS_TTL_MINUTES = 60

# Server and startup output
SERVER_HOST = '0.0.0.0'
SERVER_PORT = int(os.environ.get("PORT", "5123"))
SERVER_WORKERS = 1  # Shared process for the in-memory caches and rate limiter
SERVER_THREADS = 8
SERVER_MAX_REQUESTS = 0
SERVER_MAX_REQUESTS_JITTER = 0
SERVER_TIMEOUT_SECONDS = 30
SERVER_GRACEFUL_TIMEOUT_SECONDS = 10
STARTUP_SEPARATOR_WIDTH = 60

# Browser display settings (injected into the HTML template)
SHOWCASE_INTERVAL_MS = 12000
RESULT_RENDER_CHUNK = 60
SCROLL_MARGIN_PX = 1000
SHINY_GEM_SCORE_THRESHOLD = 1000
SHINY_DEPTH_THRESHOLD = 30
SHINY_CONVERSION_THRESHOLD = 0.15  # conversion uses chats + downloads exposure
SHINY_MULTI_MIN_SIGNALS = 2
CARD_TAG_LIMIT = 4
SIGNAL_BAR_FULL_SCALE = 3
SIGNAL_BAR_MIN_PERCENT = 2
TAG_BACKGROUND_LIMIT = 800
TAG_BACKGROUND_HEIGHT_MULTIPLIER = 3
TAG_BACKGROUND_COLUMNS = 8
TAG_BACKGROUND_MIN_FONT_PX = 20
TAG_BACKGROUND_FONT_RANGE_PX = 32
TAG_BACKGROUND_MIN_OPACITY = 0.08
TAG_BACKGROUND_OPACITY_RANGE = 0.08
TAG_BACKGROUND_X_JITTER = 0.7
TAG_BACKGROUND_Y_JITTER = 0.6
TAG_BACKGROUND_ROTATION_RANGE_DEGREES = 30

def get_seasonal_topic(today=None):
    """Return a showcase topic based on the current date."""
    today = today or datetime.now(timezone.utc)
    m, d = today.month, today.day

    # Check date ranges (month, day_start, day_end)
    seasons = [
        ((10, 1),  (10, 31), {'query': 'Horror halloween',       'emoji': '🎃', 'label': 'Halloween',    'min_favs': 0, 'tags': 'halloween,horror,spooky,monster'}),
        ((12, 1),  (12, 31), {'query': 'Christmas winter',       'emoji': '🎄', 'label': 'Christmas',    'min_favs': 0, 'tags': 'christmas,winter,holiday,snow'}),
        ((1, 1),   (1, 7),   {'query': 'New Year party',         'emoji': '🎆', 'label': 'New Year',     'min_favs': 0, 'tags': 'new year,party,celebration'}),
        ((2, 7),   (2, 21),  {'query': 'Romance love valentine', 'emoji': '💘', 'label': "Valentine's",  'min_favs': 0, 'tags': 'valentine,romance,dating'}),
        ((3, 14),  (3, 20),  {'query': 'drinking lucky irish',   'emoji': '☘️', 'label': "St Patrick's", 'min_favs': 0, 'tags': 'irish,lucky,drinking'}),
        ((3, 30),  (4, 2),   {'query': 'Trickster prank',        'emoji': '🃏', 'label': 'April Fools',  'min_favs': 0, 'tags': 'trickster,prank,jester'}),
        ((3, 28),  (4, 15),  {'query': 'rabbit',                 'emoji': '🐣', 'label': 'Easter',       'min_favs': 0, 'tags': 'easter,rabbit,bunny,spring'}),
        ((5, 15),  (8, 31),  {'query': '',                 'emoji': '🏖️', 'label': 'Summer',       'min_favs': 0, 'tags': 'summer,vacation,camping,island,beach', 'exclude_tags': ['hyena', 'futanari', 'femboy']}),
        ((11, 20), (11, 30), {'query': 'thanksgiving',           'emoji': '🦃', 'label': 'Thanksgiving', 'min_favs': 0, 'tags': 'thanksgiving,harvest,feast'}),
    ]

    for (m1, d1), (m2, d2), topic in seasons:
        if (m1, d1) <= (m, d) <= (m2, d2):
            return topic

    # Default fallback
    return {'query': '', 'emoji': '🧛', 'label': 'Goth', 'min_favs': 0, 'tags': 'goth,gothic'}

app = Flask(__name__)
logging.basicConfig(level=logging.INFO)

# ─── Basic Auth (toggleable) ───
# Enable by setting GEMS_AUTH_ENABLED=true and a username/password:
#   GEMS_AUTH_ENABLED=true GEMS_AUTH_USERNAME=me GEMS_AUTH_PASSWORD=secret python app.py
AUTH_ENABLED = os.environ.get('GEMS_AUTH_ENABLED', 'false').strip().lower() in ('1', 'true', 'yes', 'on')
AUTH_USERNAME = os.environ.get('GEMS_AUTH_USERNAME', 'admin')
AUTH_PASSWORD = os.environ.get('GEMS_AUTH_PASSWORD', '')

if AUTH_ENABLED and not AUTH_PASSWORD:
    logging.warning("GEMS_AUTH_ENABLED is set but GEMS_AUTH_PASSWORD is empty — all requests will be rejected.")

@app.before_request
def require_basic_auth():
    if not AUTH_ENABLED:
        return None
    auth = request.authorization
    if (auth and auth.type == 'basic' and AUTH_PASSWORD
            and hmac.compare_digest(auth.username or '', AUTH_USERNAME)
            and hmac.compare_digest(auth.password or '', AUTH_PASSWORD)):
        return None
    return Response('Authentication required.', 401,
                    {'WWW-Authenticate': 'Basic realm="Chub AI Gems"'})

# ─── Rate Limiter ───
_rate_limits = defaultdict(list)
_rate_lock = threading.Lock()

def rate_limit(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        ip = request.remote_addr
        now = time.time()
        with _rate_lock:
            _rate_limits[ip] = [t for t in _rate_limits[ip] if now - t < RATE_LIMIT_WINDOW]
            if len(_rate_limits[ip]) >= RATE_LIMIT_MAX:
                limited = True
            else:
                _rate_limits[ip].append(now)
                limited = False
        if limited:
            return jsonify({'error': 'Rate limited. Try again shortly.'}), 429
        return f(*args, **kwargs)
    return decorated

# ─── Security Headers ───
@app.after_request
def security_headers(response):
    if request.path.startswith("/api/search"):
        response.headers['Cache-Control'] = 'private, no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['X-XSS-Protection'] = '1; mode=block'
    response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
    return response


SORT_STRATEGIES = [
    'msgs_user',
    'download_count',
    'default',  # Chub's default order is by favorites
    'last_activity_at',
    'trending',
    'created_at',
]

SEASONAL_SLOT = get_seasonal_topic()
SHOWCASE_TOPICS = [
    {'query': '',                'emoji': '🎲', 'label': 'RPG',              'min_favs': 15,  'tags': 'rpg'},
    {'query': '', 'emoji': '🎩', 'label': 'Gentlemen', 'min_favs': 0, 'tags': 'fempov,male,human', 'exclusive': True, 'exclude_tags': ['anypov', 'feet', 'scat', 'diaper', 'vore', 'furry', 'genderswap', 'malepov', 'feminization', 'bbc', 'pokemon', 'femdom', 'ntr', 'cuckold', 'femboy', 'horny', 'cum toilet', 'goblin', 'cumdump', 'female monster']},
    {'query': '',            'emoji': '⚔️', 'label': 'Fantasy',          'min_favs': 0,  'tags': 'fantasy,medieval,magic,elf'},
    {'query': '',            'emoji': '⚔️', 'label': 'Dark Fantasy',          'min_favs': 0,  'tags': 'dark fantasy,slave'},
    {'query': '',            'emoji': '💕', 'label': 'Romance',          'min_favs': 0,  'tags': 'romance,dating,relationship,slowburn,Enemies to Lovers,yandere,tsundere,deredere,kuudere,caring'},
    {'query': '',    'emoji': '🚀', 'label': 'Science Fiction',  'min_favs': 0,   'tags': 'Sci-fi,Science Fiction,Cyberpunk,Space,Robot Girl,Robot,Android,AI,Science'},
    {'query': '',             'emoji': '⚔️', 'label': 'Isekai',           'min_favs': 0, 'tags': 'isekai,reincarnation'},
    SEASONAL_SLOT,
    {'query': '',              'emoji': '🌸', 'label': 'Anime',            'min_favs': 0,   'tags': 'anime,manga,waifu,anime game characters,webtoon,kemonomimi,mecha'},
    {'query': 'Roleplay',           'emoji': '🎭', 'label': 'Roleplay',         'min_favs': 0,   'tags': 'roleplay,rp'},
    {'query': '',  'emoji': '🧟', 'label': 'Apocalypse',       'min_favs': 0,   'tags': 'apocalypse,Post-apocalypse,zombies,zombie Apocalypse', 'exclude_tags': ['futanari', 'gentle femdom']},
    {'query': '',          'emoji': '💛', 'label': 'Wholesome',        'min_favs': 0,   'tags': 'wholesome,cute,comfort,fluff', 'exclude_tags': ['angst', 'rude', 'public humiliation']},
    {'query': '',     'emoji': '☯', 'label': 'The Dao',        'min_favs': 0,   'tags': 'wuxia,xianxia,cultivation,dual cultivation,murim,ancient china,china'},
]

# Simple in-memory cache for showcase data
_showcase_cache = {'data': None, 'ts': 0}
_showcase_lock = threading.Lock()
_search_cache = {}  # key: frozen params (sort-independent) → {'processed', 'total', 'pool_size_raw', 'pool_size_unique', 'ts'}
_search_lock = threading.Lock()


def calculate_smoothed_depth(n_messages, n_chats):
    n_messages = float(n_messages or 0)
    n_chats = float(n_chats or 0)
    return (n_messages + C_DEPTH * PRIOR_DEPTH) / (n_chats + C_DEPTH)


def calculate_smoothed_conversion(favorites, n_chats, downloads):
    """Conversion = favorites / exposure, where exposure = chats + downloads.

    Every chat and every download is a chance to favorite, so both count; a card
    downloaded far more than it is chatted with does not look like a runaway hit.
    """
    favorites = float(favorites or 0)
    n_chats = float(n_chats or 0)
    downloads = float(downloads or 0)
    denominator = n_chats + downloads
    return (favorites + C_CONV * PRIOR_CONV) / (denominator + C_CONV)


def calculate_gem_scores(cards):
    if not cards:
        return cards
    depths = [c['smoothed_depth'] for c in cards]
    convs = [c['smoothed_conversion'] for c in cards]
    median_depth = max(statistics.median(depths), MIN_MEDIAN_DEPTH) if depths else 1.0
    median_conv = max(statistics.median(convs), MIN_MEDIAN_CONVERSION) if convs else 1.0
    for c in cards:
        norm_depth = c['smoothed_depth'] / median_depth
        norm_conv = c['smoothed_conversion'] / median_conv
        gem_depth = min(c['smoothed_depth'], DEPTH_CAP_GEM) / median_depth
        engagement = (
            gem_depth * DEPTH_MULT_GEM
            + norm_conv * CONV_MULT_GEM
        )
        c['gem_score'] = engagement * math.log(c['favorites'] + 1)
        c['norm_depth'] = norm_depth
        c['norm_conv'] = norm_conv
        c['engagement'] = engagement
        c['median_depth'] = median_depth
        c['median_conv'] = median_conv
    return cards


def fetch_chub_page(query, api_page, sort_by, nsfw, headers, topics='', inclusive_or=True,
                    min_days_ago=None, max_days_ago=None, deadline=None, username=''):
    url = "https://api.chub.ai/search"
    params = {
        'search': query,
        'first': API_PER_PAGE,
        'page': str(api_page),
        'sort': sort_by,
        'venus': 'false',
        'asc': 'false',  # descending: created_at returns the newest cards first
        'nsfw': 'true' if nsfw else 'false'
    }
    if topics.strip():
        params['topics'] = topics.strip()
        params['inclusive_or'] = 'true' if inclusive_or else 'false'
    # Chub API filters on card creation date: min/max days since creation
    if min_days_ago is not None:
        params['min_days_ago'] = str(min_days_ago)
    if max_days_ago is not None:
        params['max_days_ago'] = str(max_days_ago)
    if username:
        params['username'] = username  # only this author's cards
    response = gate.request(
        lambda left: requests.get(url, params=params, headers=headers,
                                  timeout=(min(left, API_CONNECT_TIMEOUT_SECONDS), min(left, SEARCH_READ_TIMEOUT_SECONDS))),
        deadline or time.monotonic() + scheduler.budget)
    data = response.json()["data"]
    nodes = data["nodes"]
    if not isinstance(nodes, list):
        raise ValueError("Invalid search response from Chub.")
    count = data.get("count")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        count = None  # Chub did not say how many cards match
    return nodes, count


def more_pages(page, nodes, count):
    """Whether a sort's next page can hold cards (count-based paging, after Reithan's #15).

    Pages are fetched one after another per sort, so a narrow search stops early
    instead of sending all PAGES_PER_SORT requests. An empty page always ends the
    sort. A short page ends it only when Chub's match count agrees it was the last,
    so a short page in the middle of the results cannot cut the pool off.
    """
    if page >= PAGES_PER_SORT or not nodes:
        return False
    if len(nodes) < API_PER_PAGE and count is not None and page * API_PER_PAGE >= count:
        return False
    return True


def fetch_showcase_topic(topic, headers):
    """Fetch a small set of cards for a showcase topic, score them, return top N."""
    url = "https://api.chub.ai/search"
    params = {
        'search': topic.get('query', ''),
        'first': SHOWCASE_FETCH_LIMIT,
        'page': '1',
        'sort': 'download_count',
        'venus': 'false',
        'asc': 'false',
        'nsfw': 'true',
        'include_forks': 'false'
    }
    # Use tags if provided for tighter showcase results
    if topic.get('tags'):
        params['topics'] = topic['tags']
        # Use exclusive (AND) mode if specified, otherwise default to OR
        if topic.get('exclusive'):
            params['inclusive_or'] = 'false'
        else:
            params['inclusive_or'] = 'true'
    try:
        r = gate.request(lambda left: requests.get(
            url, params=params, headers=headers,
            timeout=(min(left, API_CONNECT_TIMEOUT_SECONDS), min(left, SHOWCASE_READ_TIMEOUT_SECONDS))),
            time.monotonic() + scheduler.budget)
        if r.status_code != 200:
            app.logger.warning(f"Showcase fetch non-200 (topic={topic.get('label')}): {r.status_code}")
            return None  # a failure, not an empty topic: see get_showcase_data
        data = r.json()
        nodes = data.get('data', {}).get('nodes', [])

        cards = []
        for node in nodes:
            favs = int(node.get('n_favorites', 0) or 0)
            chats = int(node.get('nChats', 0) or 0)
            messages = int(node.get('nMessages', 0) or 0)
            downloads = int(node.get('starCount', 0) or 0)

            if chats < SHOWCASE_MIN_CHATS or messages < SHOWCASE_MIN_MESSAGES:
                continue

            fp = node.get('fullPath', '')
            author = fp.split('/')[0] if '/' in fp else fp

            cards.append({
                'name': node.get('name', 'Untitled'),
                'author': author,
                'author_path': fp,
                'avatar_url': node.get('avatar_url', ''),
                'downloads': downloads,
                'favorites': favs,
                'chats': chats,
                'messages': messages,
                'topics': node.get('topics', []),  # needed for exclusion
                'smoothed_depth': calculate_smoothed_depth(messages, chats),
                'smoothed_conversion': calculate_smoothed_conversion(favs, chats, downloads),
            })

        # Exclude unwanted tags
        exclude = topic.get('exclude_tags', [])
        if exclude:
            exclude_lower = {t.lower().strip() for t in exclude}
            before = len(cards)
            cards = [
                c for c in cards
                if not any(
                    t.lower().strip() in exclude_lower
                    for t in c.get('topics', [])
                )
            ]
            app.logger.info(
                f"Showcase [{topic.get('label')}]: excluded {before - len(cards)} cards"
            )

        cards = calculate_gem_scores(cards)
        cards.sort(key=lambda x: x.get('gem_score', 0), reverse=True)
        return cards[:SHOWCASE_CARDS_PER_TOPIC]
    except Exception as e:
        app.logger.warning(f"Showcase topic '{topic.get('label')}' failed: {e}")
        return None


def get_showcase_data():
    """Return showcase data, using cache if fresh."""
    global _showcase_cache
    now = time.time()
    if _showcase_cache['data'] and (now - _showcase_cache['ts']) < SHOWCASE_CACHE_TTL:
        return _showcase_cache['data']

    with _showcase_lock:
        now = time.time()
        if _showcase_cache['data'] and (now - _showcase_cache['ts']) < SHOWCASE_CACHE_TTL:
            return _showcase_cache['data']

        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                          'AppleWebKit/537.36 (KHTML, like Gecko) '
                          'Chrome/119.0.0.0 Safari/537.36'
        }

        topics = [t for _, t in topic_rows()]
        result = []
        failed = 0
        with ThreadPoolExecutor(max_workers=SHOWCASE_FETCH_WORKERS) as executor:
            futures = {
            executor.submit(fetch_showcase_topic, t, headers): t
            for t in topics
        }
            for future in as_completed(futures):
                topic = futures[future]
                cards = future.result()
                if cards is None:
                    failed += 1
                    cards = []
                result.append({
                    'query': topic['query'],
                    'emoji': topic['emoji'],
                    'label': topic['label'],
                    'min_favs': topic.get('min_favs', 0),
                    'tags': topic.get('tags', ''),
                    'exclusive': topic.get('exclusive', False),  # ← add this
                    'exclude_tags': topic.get('exclude_tags', []),
                    'cards': cards
                })

        # Preserve the original topic order
        order = {t['label']: i for i, t in enumerate(topics)}
        result.sort(key=lambda x: order.get(x['label'], 99))

        # Failed topics are not cached for the full TTL (after Reithan's #9): if every
        # topic failed, keep serving the previous data; on any failure, retry in
        # SHOWCASE_RETRY_SECONDS instead of showing empty topics for a day.
        if failed == len(topics) and _showcase_cache['data']:
            result = _showcase_cache['data']
        ts = now if not failed else now - SHOWCASE_CACHE_TTL + SHOWCASE_RETRY_SECONDS
        _showcase_cache = {'data': result, 'ts': ts}
        return result


@app.get("/")
@app.get("/search")
def home():
    return render_template("gallery.html", sorts=SORT_KEYS)


@app.route('/api/showcase')
@rate_limit
def showcase_api():
    """Return pre-scored top cards for each showcase topic. Cached for 24h."""
    try:
        data = get_showcase_data()
        return jsonify(data)
    except Exception as e:
        app.logger.warning(f"Showcase API failed: {e}")
        return jsonify([])

@app.route('/rss')
@app.route('/rss/<category>')
@rate_limit
def rss_feed(category=None):
    """RSS feed of top gems, optionally filtered by category."""
    min_gem = RSS_MIN_GEM_SCORE

    # Use showcase data as the source — already cached and scored
    showcase = get_showcase_data()

    # Validate category
    if category:
        valid = {topic['label'].lower() for topic in showcase}
        if category.lower() not in valid:
            labels = ', '.join(sorted(t['label'] for t in showcase))
            return jsonify({'error': f'Unknown category. Available: {labels}'}), 404

    items = []
    for topic in showcase:
        if category and topic['label'].lower() != category.lower():
            continue
        for card in topic.get('cards', []):
            if card.get('gem_score', 0) >= min_gem:
                items.append({
                    'topic': topic['label'],
                    'emoji': topic['emoji'],
                    **card
                })

    items.sort(key=lambda x: x.get('gem_score', 0), reverse=True)
    items = items[:RSS_MAX_ITEMS]

    now = datetime.now(timezone.utc).strftime('%a, %d %b %Y %H:%M:%S +0000')

    rss_items = ''
    for item in items:
        name = xml_escape(item.get('name', 'Untitled'))
        author = xml_escape(item.get('author', 'unknown'))
        topic = xml_escape(item.get('topic', ''))
        link = "https://chub.ai/characters/" + xml_escape(item.get('author_path', ''))
        score = round(item.get('gem_score', 0))
        depth = round(item.get('smoothed_depth', 0))
        conv = round(item.get('smoothed_conversion', 0) * 100, 1)

        rss_items += f"""
        <item>
            <title>💎 {score} — {name}</title>
            <link>{link}</link>
            <guid>{link}</guid>
            <description>{topic} | Depth: {depth} | Conv: {conv}% | by @{author}</description>
            <pubDate>{now}</pubDate>
            <category>{topic}</category>
        </item>"""

    title = f"Chub AI Gems — {xml_escape(category)}" if category else "Chub AI Gems — Top Discoveries"

    rss = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
    <channel>
        <title>{title}</title>
        <link>http://localhost:{SERVER_PORT}</link>
        <description>High-engagement character card discoveries from Chub.ai</description>
        <lastBuildDate>{now}</lastBuildDate>
        <ttl>{RSS_TTL_MINUTES}</ttl>
        {rss_items}
    </channel>
</rss>"""

    response = app.response_class(rss, mimetype='application/rss+xml')
    return response


SORT_KEYS = {
    'gem_score': lambda x: x.get('gem_score', 0),
    'depth': lambda x: x['smoothed_depth'],
    'conversion': lambda x: x['smoothed_conversion'],
    'favorites': lambda x: x['favorites'],
    'downloads': lambda x: x['downloads'],
    'chats': lambda x: x['chats'],
    'messages': lambda x: x['messages'],
}


def _sorted_response(entry, sort_strategy):
    key_fn = SORT_KEYS.get(sort_strategy, SORT_KEYS['gem_score'])
    ordered = [public(c) for c in sorted(entry['processed'], key=key_fn, reverse=True)]
    return {'stale': entry.get("stale", False), 'results': ordered, 'total': entry['total'],
            'pool_size_raw': entry['pool_size_raw'], 'pool_size_unique': entry['pool_size_unique']}


def parameters():
    query = request.args.get('query', '')[:QUERY_MAX_LENGTH]
    topics = request.args.get('topics', '')[:TOPICS_MAX_LENGTH]
    exclude_raw = request.args.get('exclude_tags', '')[:EXCLUDE_TAGS_MAX_LENGTH]
    exclude_set = {t.lower().strip() for t in exclude_raw.split(',') if t.strip()}
    inclusive_or = request.args.get('inclusive_or', 'true') == 'true'
    sort_strategy = request.args.get('sort', 'gem_score')
    if sort_strategy not in ('gem_score', 'depth', 'conversion', 'favorites', 'downloads', 'chats', 'messages'):
        sort_strategy = 'gem_score'
    try: min_favs = max(0, min(int(request.args.get('min_favs', '0') or 0), MAX_COUNT_FILTER))
    except (ValueError, TypeError): min_favs = 0
    try: min_chats = max(0, min(int(request.args.get('min_chats', '0') or 0), MAX_COUNT_FILTER))
    except (ValueError, TypeError): min_chats = 0
    try: min_msgs = max(0, min(int(request.args.get('min_msgs', '0') or 0), MAX_COUNT_FILTER))
    except (ValueError, TypeError): min_msgs = 0
    nsfw = request.args.get('nsfw', 'true') == 'true'

    def parse_days(name):
        raw = request.args.get(name, '').strip()
        if not raw:
            return None
        try:
            return max(0, min(int(raw), MAX_CARD_AGE_DAYS))
        except (ValueError, TypeError):
            return None
    min_days_ago = parse_days('min_days_ago')
    max_days_ago = parse_days('max_days_ago')
    username = request.args.get('username', '').strip()[:USERNAME_MAX_LENGTH]
    if not all(ch.isalnum() or ch in '_-.' for ch in username):
        username = ''

    topics = ','.join(sorted({t.strip().lower() for t in topics.split(',') if t.strip()}))
    return (query.lower().strip(), topics.lower().strip(), inclusive_or, min_favs, min_chats, min_msgs, nsfw, frozenset(exclude_set), min_days_ago, max_days_ago, username), sort_strategy

def cached_entry(key, ttl):
    with _search_lock:
        entry = _search_cache.get(key)
        if entry and time.time() - entry['ts'] < ttl:
            return entry


def execute(job):
    cache_key = job.key
    cached = cached_entry(cache_key, SEARCH_CACHE_TTL)
    if cached:
        return cached
    query, topics, inclusive_or, min_favs, min_chats, min_msgs, nsfw, exclude_set, min_days_ago, max_days_ago, username = cache_key
    now = time.time()
    try:
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                          'AppleWebKit/537.36 (KHTML, like Gecko) '
                          'Chrome/119.0.0.0 Safari/537.36'
        }

        card_map = {}
        total_raw = 0

        # Each sort walks its pages in order and stops once the results run out;
        # the upstream gate, not this pool, sets the request rate.
        job.total = len(SORT_STRATEGIES) * PAGES_PER_SORT
        with ThreadPoolExecutor(max_workers=SEARCH_FETCH_WORKERS) as executor:
            futures = {}

            def submit(sort_by, pg):
                future = executor.submit(fetch_chub_page, query, pg, sort_by, nsfw, headers, topics, inclusive_or, min_days_ago, max_days_ago, job.deadline, username)
                futures[future] = (sort_by, pg)
                return future

            pending = {submit(sort_by, 1) for sort_by in SORT_STRATEGIES}
            ready = []
            while pending or ready:
                if not ready:
                    done, pending = wait(pending, return_when=FIRST_COMPLETED)
                    ready = list(done)
                future = ready.pop()
                sort_by, pg = futures[future]
                try:
                    nodes, count = future.result()
                except Exception:
                    for other in futures:
                        other.cancel()
                    raise
                job.completed += 1
                if more_pages(pg, nodes, count):
                    pending.add(submit(sort_by, pg + 1))
                else:
                    job.total -= PAGES_PER_SORT - pg
                total_raw += len(nodes)
                for node in nodes:
                    fp = node.get('fullPath', '')
                    if not fp:
                        continue
                    if fp in card_map:
                        card_map[fp]['found_in'].add(sort_by)
                        # Union topics from all sources
                        existing = set(card_map[fp]['node'].get('topics', []))
                        incoming = set(node.get('topics', []))
                        if incoming - existing:
                            card_map[fp]['node']['topics'] = list(existing | incoming)
                    else:
                        card_map[fp] = {'node': node, 'found_in': {sort_by}}

        pool_unique = len(card_map)

        processed = []
        for fp, entry in card_map.items():
            node = entry['node']
            found_in = entry['found_in']
            favs = int(node.get('n_favorites', 0) or 0)
            chats = int(node.get('nChats', 0) or 0)
            messages = int(node.get('nMessages', 0) or 0)
            downloads = int(node.get('starCount', 0) or 0)

            if favs < min_favs or chats < min_chats or messages < min_msgs:
                continue
            # Tag exclusion
            if exclude_set:
                card_topics = {t.lower().strip() for t in node.get('topics', [])}
                if card_topics & exclude_set:
                    continue

            raw_depth = messages / chats if chats > 0 else 0.0
            raw_conversion = favs / chats if chats > 0 else 0.0
            smoothed_depth = calculate_smoothed_depth(messages, chats)
            smoothed_conversion = calculate_smoothed_conversion(favs, chats, downloads)
            author = fp.split('/')[0] if '/' in fp else fp

            created_at = node.get('createdAt') or ''
            days_old = None
            if created_at:
                try:
                    created_dt = datetime.fromisoformat(created_at.replace('Z', '+00:00'))
                    days_old = max(0, (datetime.now(timezone.utc) - created_dt).days)
                except (ValueError, TypeError):
                    pass

            processed.append({
                'id': node.get('id'),
                'nsfw': node.get('nsfw') if isinstance(node.get('nsfw'), bool) else (False if not nsfw else None),
                'is_fork': bool(node.get('forkedFrom') or node.get('isFork')),
                'name': node.get('name') or 'Untitled',
                'tagline': node.get('tagline', ''),
                'author': author,
                'author_path': fp,
                'avatar_url': node.get('avatar_url', ''),
                'downloads': downloads,
                'favorites': favs,
                'chats': chats,
                'messages': messages,
                'raw_depth': raw_depth,
                'raw_conversion': raw_conversion,
                'smoothed_depth': smoothed_depth,
                'smoothed_conversion': smoothed_conversion,
                'created_at': created_at,
                'days_old': days_old,
                'topics': node.get('topics', []),
                '_missing_counts': [name for name, upstream in (('favorites','n_favorites'),
                    ('chats','nChats'),('messages','nMessages'),('downloads','starCount')) if node.get(upstream) is None],
                'found_in': sorted(list(found_in))
            })

        processed = calculate_gem_scores(processed)
        for card in processed:
            card['rarity'] = rarity(card)

        new_entry = {'processed': processed, 'total': len(processed),
                     'pool_size_raw': total_raw, 'pool_size_unique': pool_unique, 'ts': now}

        with _search_lock:
            _search_cache[cache_key] = new_entry
            stale = [k for k, v in _search_cache.items() if (now - v['ts']) > SEARCH_CACHE_TTL * SEARCH_CACHE_STALE_TTL_MULTIPLIER]
            for k in stale:
                _search_cache.pop(k, None)
            while len(_search_cache) > SEARCH_CACHE_MAX:
                oldest = min(_search_cache, key=lambda k: _search_cache[k]['ts'])
                _search_cache.pop(oldest, None)

        try:
            catalog.ingest(processed, now, cache_key)
        except Exception:
            app.logger.exception("Discovery ingestion failed")
        return new_entry
    except Exception as exc:
        stale = cached_entry(cache_key, SEARCH_CACHE_TTL * SEARCH_CACHE_STALE_TTL_MULTIPLIER)
        if stale:
            return {**stale, "stale": True}
        if isinstance(exc, Blocked):
            raise RuntimeError(str(exc)) from None
        if gate.cooldown():
            raise RuntimeError(str(gate.blocked(gate.cooldown()))) from None
        raise RuntimeError("Chub search could not complete. Please retry later.") from None


def topic_rows():
    for topic in SHOWCASE_TOPICS:
        if topic is SEASONAL_SLOT:
            yield "seasonal", get_seasonal_topic()
        else:
            yield topic["label"].lower().replace(" ", "-"), topic


def rarity(c):
    signals = [c["gem_score"] >= SHINY_GEM_SCORE_THRESHOLD,
               c["smoothed_depth"] >= SHINY_DEPTH_THRESHOLD,
               c["smoothed_conversion"] >= SHINY_CONVERSION_THRESHOLD]
    if sum(signals) >= SHINY_MULTI_MIN_SIGNALS:
        return "Prismatic"
    return next((name for name, active in zip(("Gold","Sapphire","Rose"),signals) if active), "Obsidian")


def score_catalog(cards):
    for c in cards:
        c["smoothed_depth"] = calculate_smoothed_depth(c["messages"], c["chats"])
        c["smoothed_conversion"] = calculate_smoothed_conversion(c["favorites"], c["chats"], c["downloads"])
    return calculate_gem_scores(cards)


def topic_key(topic):
    """The full-search key behind a discovery topic row (same shape as parameters())."""
    tags = ','.join(sorted({t.strip().lower() for t in topic.get('tags', '').split(',') if t.strip()}))
    return (topic.get('query', '').lower().strip(), tags, not topic.get('exclusive'),
            topic.get('min_favs', 0), SHOWCASE_MIN_CHATS, SHOWCASE_MIN_MESSAGES, True,
            frozenset(t.lower().strip() for t in topic.get('exclude_tags', []) if t.strip()),
            None, None, '')


def discovery_searches():
    """Every landing-page discovery search: the catalog-wide pool, then each topic row."""
    return [(DISCOVERY_CATALOG_ROW, ('', '', True, 0, 0, 0, True, frozenset(), None, None, '')),
            *((row, topic_key(topic)) for row, topic in topic_rows())]


def rate_authors(cards):
    """Authors row: each author's catalog cards summed, then scored like one card.

    Totals of favorites, chats, messages and downloads go through the card
    smoothing formulas; medians come from the pool of eligible authors.
    """
    groups = defaultdict(list)
    for c in cards:
        name = (c.get('author') or '').strip()
        if name and name.casefold() not in AUTHOR_EXCLUDED:
            groups[name.casefold()].append(c)
    authors = []
    for own in groups.values():
        if len(own) < AUTHOR_MIN_CARDS:
            continue
        top = max(own, key=lambda c: c.get('gem_score', 0))
        totals = {k: sum(c.get(k) or 0 for c in own) for k in ('favorites', 'chats', 'messages', 'downloads')}
        tag_counts = Counter(t for c in own for t in c.get('topics', []))
        authors.append({
            'kind': 'author',
            'author': top['author'],
            'name': top['author'],
            'author_path': top['author'],
            'avatar_url': top.get('avatar_url', ''),
            'nsfw': top.get('nsfw'),
            'card_count': len(own),
            'topics': [t for t, _ in tag_counts.most_common(4)],
            # Lets catalog filters on the full author list work like on cards.
            'days_old': None,
            '_tags': {t.strip().casefold() for t in tag_counts},
            '_text': ' '.join([top['author'], *tag_counts]).casefold(),
            **totals,
            'smoothed_depth': calculate_smoothed_depth(totals['messages'], totals['chats']),
            'smoothed_conversion': calculate_smoothed_conversion(
                totals['favorites'], totals['chats'], totals['downloads']),
        })
    calculate_gem_scores(authors)
    for a in authors:
        a['rarity'] = rarity(a)
    return authors


def favorite_confidence(card):
    """Instant Favorites ranking: conversion lower bound with the scoring prior."""
    return conversion_confidence(card, C_CONV, PRIOR_CONV)


catalog = Catalog(score_catalog, rarity, topic_rows, (SHOWCASE_MIN_CHATS, SHOWCASE_MIN_MESSAGES),
                  discovery_searches, favorite_confidence, rate_authors)
scheduler = Scheduler(execute)
gate = UpstreamGate()
refresher = Refresher(scheduler, catalog, discovery_searches, SEARCH_CACHE_TTL, app.logger,
                      cooldown=gate.cooldown)


def start_discovery_refresh():
    """Queue the discovery searches now and again as each one's cache expires."""
    if os.environ.get("GEMS_DISCOVERY_REFRESH", "true").strip().lower() in ("1", "true", "yes", "on"):
        refresher.start()


@app.before_request
def ensure_discovery_refresh():
    # Launchers start it at boot; this covers servers that import app:app directly.
    if refresher.thread is None:
        start_discovery_refresh()


@app.get("/api/discovery")
def discovery_home():
    snap = catalog.snapshot(request.args.get("nsfw", "true") == "true")
    return jsonify(snap['home'])


@app.get("/api/catalog")
def catalog_results():
    key, sort = parameters()
    snap = catalog.snapshot(key[6], request.args.get("version"))
    if snap is None:
        return jsonify(error="Catalog snapshot expired. Refresh to load current results."), 410
    row = snap["rows"].get(request.args.get("row"))
    if "row" in request.args and not row:
        return jsonify(error="Unknown discovery row."), 404
    pool = row["cards"] if row else snap["cards"]
    has_filters = any((key[0], key[1], *key[3:6], key[7], key[8] is not None, key[9] is not None, key[10]))
    cards = [c for c in pool if matches(c, key)] if has_filters else pool
    if "sort" in request.args:
        cards = sorted(cards,key=SORT_KEYS[sort], reverse=True)
    offset = max(0,request.args.get("offset", 0, type=int))
    limit = min(60,max(1,request.args.get("limit", 48, type=int)))
    return jsonify(results=[public(c) for c in cards[offset:offset+limit]], total=len(cards),
                   version=snap["version"], title=row["title"] if row else "Catalog", source="catalog")


@app.get("/api/queue")
def queue_metrics():
    with scheduler.lock:
        scheduler.clean()
        counts = dict(scheduler.counts, queued=len(scheduler.queue), active=scheduler.active,
                      rate_limits=gate.events)
    try:
        refreshed = catalog.refreshed()
    except Exception:
        refreshed = {}
    counts["discovery"] = dict(
        running=refresher.current,
        rows={row: dict(refreshed=refreshed[row][1] if row in refreshed else None,
                        expires=refreshed[row][1] + SEARCH_CACHE_TTL if row in refreshed else None)
              for row, _ in discovery_searches()})
    return jsonify(counts)


@app.get("/api/query")
@app.post("/api/search")
@rate_limit
def query_api():
    key, sort = parameters()
    entry = cached_entry(key, SEARCH_CACHE_TTL)
    if entry:
        with scheduler.lock:
            scheduler.counts["cache_hits"] += 1
        return jsonify(**_sorted_response(entry, sort), source="search cache")
    try:
        token, job = scheduler.submit(key, sort)
    except Busy:
        return jsonify(error="Search queue is full. Please retry shortly."), 503, {"Retry-After":"5"}
    if request.method == "POST":
        return jsonify(token=token), 202
    try:
        job.done.wait(scheduler.queue_ttl + scheduler.budget + SEARCH_READ_TIMEOUT_SECONDS)
        if job.result is None:
            return jsonify(error=job.error or "Search expired."), 502
        return jsonify(_sorted_response(job.result, sort))
    finally:
        scheduler.detach(token)


@app.route("/api/search/<token>", methods=["GET","DELETE"])
def search_status(token):
    if request.method == "DELETE":
        return (jsonify(state="cancelled"), 200) if scheduler.detach(token) else (jsonify(state="expired"),410)
    with scheduler.lock:
        scheduler.clean()
        subscription = scheduler.tokens.get(token)
        if subscription is None:
            return jsonify(state="expired",error="Search subscription expired."), 410
        job, sort = subscription
        status = dict(state=job.state, pages=job.completed, total_pages=job.total or len(SORT_STRATEGIES)*PAGES_PER_SORT)
        if job.state == "queued":
            status["position"] = scheduler.queue.index(job) + 1
        if job.state == "running" and gate.until > time.monotonic():
            status.update(state="cooldown", retry_after=math.ceil(gate.until-time.monotonic()))
        if job.error:
            status["error"] = job.error
        result = job.result if job.state == "completed" else None
    if result is not None:
        status.update(_sorted_response(result, sort), source="Chub search")
    return jsonify(status)


if __name__ == '__main__':
    total_calls = len(SORT_STRATEGIES) * PAGES_PER_SORT
    print("=" * STARTUP_SEPARATOR_WIDTH)
    print("  💎 Chub AI Gems — Discovery Catalog")
    print("=" * STARTUP_SEPARATOR_WIDTH)
    print(f"  Search: {len(SORT_STRATEGIES)} pools × {PAGES_PER_SORT} pages = {total_calls} calls")
    print(f"  Discovery: {len(discovery_searches())} full searches, refreshed as cache expires ({SEARCH_CACHE_TTL}s)")
    print(f"  Showcase: {len(SHOWCASE_TOPICS)} topics × top {SHOWCASE_CARDS_PER_TOPIC} each (cached {SHOWCASE_CACHE_TTL}s)")
    print(f"  Gem = (depth/med + conv/med) × log(favs + 1)")
    if AUTH_ENABLED:
        print(f"  Basic auth: ENABLED (user: {AUTH_USERNAME})")
    else:
        print("  Basic auth: disabled (set GEMS_AUTH_ENABLED=true to enable)")
    print("=" * STARTUP_SEPARATOR_WIDTH)
    print(f"  http://localhost:{SERVER_PORT}")
    print("=" * STARTUP_SEPARATOR_WIDTH)

    try:
        from gunicorn.app.base import BaseApplication
    except ImportError:
        from waitress import serve
        start_discovery_refresh()
        serve(app, host=SERVER_HOST, port=SERVER_PORT, threads=SERVER_THREADS)
    else:
        class GemsServer(BaseApplication):
            # Serves this module's app in-process so the worker owns the same
            # scheduler, caches and discovery refresher.
            def load_config(self):
                options = {
                    # Single worker + threads: in-memory caches & rate limiter are per-process,
                    # so one shared process keeps them coherent (app is I/O-bound on the Chub API).
                    'workers': SERVER_WORKERS,
                    'bind': f'{SERVER_HOST}:{SERVER_PORT}',
                    'max_requests': SERVER_MAX_REQUESTS,                # Recycle after the configured request count
                    'max_requests_jitter': SERVER_MAX_REQUESTS_JITTER,  # Stagger so they don't all die at once
                    'timeout': SERVER_TIMEOUT_SECONDS,                  # Kill stuck workers
                    'graceful_timeout': SERVER_GRACEFUL_TIMEOUT_SECONDS,  # Allow active requests to finish
                    'worker_class': 'gthread',                          # Threaded workers for I/O-heavy API calls
                    'threads': SERVER_THREADS,                          # Threads per worker
                    # Threads do not survive fork: start discovery inside the worker.
                    'post_worker_init': lambda worker: start_discovery_refresh(),
                }
                for name, value in options.items():
                    self.cfg.set(name, value)

            def load(self):
                return app

        GemsServer().run()
