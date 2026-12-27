"""Bounded article enrichment for headline-only AI technique disputes.

Only explicitly supported publisher hosts are fetched. RSS fields are immutable;
article identity and body provenance are retained separately for audit.
"""
import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

from src.processors.technical_context import (
    contextual_excerpt,
    needs_institution_context,
    needs_technical_context,
)
from src.utils.news_facts import canonical_fact
from src.utils.runtime_budget import RuntimeBudget

logger = logging.getLogger(__name__)
_HOSTS = {'www.digitaltoday.co.kr', 'digitaltoday.co.kr', 'www.cnbc.com', 'www.tomshardware.com', 'tomshardware.com',
          'www.reuters.com', 'www.ft.com', 'www.bloomberg.com', 'www.benzinga.com', 'www.asml.com',
          'www.microsoft.com', 'blogs.nvidia.com', 'www.nvidia.com', 'www.amd.com', 'scanx.trade',
          'finance.yahoo.com', 'news.yahoo.com', 'www.storyboard18.com', 'www.livemint.com'}
_HOSTS.update({'www.nbcnews.com', 'www.theguardian.com', 'fortune.com', 'www.forbes.com',
               'www.theverge.com', 'qz.com', 'www.qz.com'})
_SOURCE_LABELS = {'reuters', 'financial times', 'ft', 'bloomberg', 'benzinga', 'asml',
                  'microsoft blog', 'nvidia blog', 'nvidia', 'amd', 'amd ir', 'cnbc', 'scanx.trade',
                  'digitaltoday', 'digital today', "tom's hardware", "yahoo", "yahoo finance",
                  'storyboard 18', 'storyboard18', 'livemint'}
_SOURCE_LABELS.update({'nbc news', 'the guardian', 'guardian', 'fortune', 'forbes',
                       'the verge', 'quartz', 'qz.com'})
_HOSTS.update({'stocktwits.com', 'www.stocktwits.com', 'moneywise.com', 'www.moneywise.com',
               'www.businessinsider.com', 'www.wsj.com'})
_SOURCE_LABELS.update({'stocktwits', 'moneywise', 'moneywise.com', 'business insider',
                       'wsj', 'wall street journal'})
# A host spelling such as Bloomberg.com was already eligible for a lookup.
# It is not permission to publish an undated mirror as recent reporting.
_LOOKUP_LABELS = _SOURCE_LABELS | {host.removeprefix('www.') for host in _HOSTS}
_MAX_BYTES = 1_000_000


def _publisher_url(url):
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or parsed.hostname not in _HOSTS
            or parsed.username or parsed.password or parsed.port not in (None, 443)):
        raise ValueError('unsupported_publisher')
    return url


def _resolve(url):
    parsed = urlsplit(url)
    if parsed.scheme == 'https' and parsed.hostname == 'news.google.com' and parsed.path.startswith('/rss/articles/'):
        from googlenewsdecoder import new_decoderv1
        result = new_decoderv1(url)
        if not result.get('status'):
            raise ValueError('rss_resolution_failed')
        url = result.get('decoded_url', '')
    return _publisher_url(url)


def _fetch(url):
    # No automatic redirects to an unvalidated host; no credentials/cookies.
    with requests.Session() as session:
        session.trust_env = False
        with session.get(_publisher_url(url), timeout=(4, 6), stream=True, allow_redirects=False) as response:
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError('redirect_or_non_article')
            if 'text/html' not in response.headers.get('Content-Type', '').lower():
                raise ValueError('not_html')
            data = bytearray()
            for chunk in response.iter_content(16384):
                data.extend(chunk)
                if len(data) > _MAX_BYTES:
                    raise ValueError('article_too_large')
            return bytes(data)


_ARTICLE_TYPES = {
    'Article', 'NewsArticle', 'AnalysisNewsArticle', 'OpinionNewsArticle', 'ReportageNewsArticle',
    'BackgroundNewsArticle', 'ReviewNewsArticle', 'BlogPosting', 'TechArticle',
}
_MAX_BODY = 12_000
_EXCLUDED = 'style, nav, aside, figure, footer, template, noscript'


@dataclass(frozen=True)
class _PublisherArticle:
    published_at: str = ''
    date_conflict: bool = False
    body: str = ''
    body_error: str = ''


def _literals(value):
    """JSON-LD scalar, value object, or list. Never borrow a nested object's fields."""
    for part in value if isinstance(value, list) else [value]:
        if isinstance(part, dict):
            part = part.get('@value')
        if isinstance(part, str) and part.strip():
            yield part.strip()


def _matching_articles(soup, headline, page_matches):
    for script in soup.find_all('script', type=re.compile(r'^application/ld\+json\s*(?:;|$)', re.I)):
        try:
            pending = [json.loads((script.string or script.get_text()).lstrip('\ufeff'))]
        except (ValueError, RecursionError):
            continue
        while pending:
            node = pending.pop()
            if isinstance(node, list):
                pending.extend(node)
            elif isinstance(node, dict):
                # Only traverse graph and primary-entity edges. Images, comments,
                # related links and live updates can have their own datePublished.
                pending.extend(node[k] for k in ('@graph', '@included', 'mainEntity') if k in node)
                types = {re.sub('^https?://schema.org/', '', kind) for kind in _literals(node.get('@type'))}
                typed = bool(types & _ARTICLE_TYPES)
                if not typed and ('@type' in node or not page_matches):
                    continue
                titles = node.get('headline', node.get('name') if typed else None)
                if {canonical_fact(text) for text in _literals(titles)} == {headline}:
                    yield node


def _publication_time(raw):
    """Accept ISO publication instants only. Never infer an offset or local day."""
    if not isinstance(raw, str):
        return None
    raw = raw.strip().upper()
    if not re.fullmatch(r'\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?[0-5]\d)', raw):
        return None
    try:
        value = datetime.fromisoformat(raw)
        if abs(value.utcoffset().total_seconds()) <= 14 * 3600:
            value.astimezone(UTC)  # Check for overflow before the date-window gate.
            return value
    except (ValueError, OverflowError):
        pass
    return None


def _page_dates(soup):
    for tag in soup.find_all(['meta', 'time']):
        labels = {tag.get(k, '').casefold() for k in ('property', 'itemprop', 'name')}
        if not labels & {'article:published_time', 'datepublished'}:
            continue
        if any('modified' in label or 'updated' in label for label in labels):
            continue
        if tag.find_parent(['video', 'audio', 'picture']):
            continue
        scope = tag.find_parent(attrs={'itemscope': True})
        if scope and scope.get('itemtype', '').rsplit('/', 1)[-1] not in _ARTICLE_TYPES:
            continue
        yield tag.get('content') or tag.get('datetime')


def _body_text(container):
    paragraphs = []
    size = 0
    for block in container.select('p, blockquote'):
        if block.name == 'blockquote' and block.find('p'):
            continue
        text = block.get_text(' ', strip=True)
        if size + len(text) > _MAX_BODY:
            break
        if text:
            paragraphs.append(text)
            size += len(text) + 1
    return '\n'.join(paragraphs)


def _structured_body(nodes):
    # No descriptions or teasers. Multiple versions cannot be stitched into a quote.
    bodies = {body for node in nodes if '@type' in node for body in _literals(node.get('articleBody'))}
    if len(bodies) != 1:
        return ''
    text = bodies.pop()
    if re.search(r'<[a-zA-Z]', text):
        fragment = BeautifulSoup(text, 'html.parser')
        for tag in fragment.select(_EXCLUDED + ', script'):
            tag.decompose()
        text = _body_text(fragment) if fragment.select_one('p, blockquote') else fragment.get_text(' ', strip=True)
    return text if len(text) <= _MAX_BODY else ''


def _publisher_article(html, title, source):
    """Bind the date and source text to the same article in a single page parse."""
    from src.processors.news_selection import editorial_headline_excerpt

    headline = re.sub(r'\s*[-–—|]\s*' + re.escape(source) + r'\s*$', '', title, flags=re.I) if source else title
    headline = canonical_fact(editorial_headline_excerpt(headline) or headline)
    soup = BeautifulSoup(html, 'html.parser')
    for tag in soup.select(_EXCLUDED + ', article article'):
        tag.decompose()
    headings = {canonical_fact(h.get_text(' ', strip=True)) for h in soup.select('h1')}
    if not headings:
        headings = {canonical_fact(h.get('content', '')) for h in soup.select('meta[property="og:title"]')}
    if not headline or (headings and headings != {headline}):
        return _PublisherArticle(body_error='article_title_mismatch')

    nodes = list(_matching_articles(soup, headline, bool(headings)))
    if not headings and not nodes:
        return _PublisherArticle(body_error='article_title_mismatch')
    raw_dates = [date for node in nodes for date in _literals(node.get('datePublished'))]
    body = ''
    container = None
    if headings:
        # A JSON-LD-only identity validates only its own fields, never adjacent HTML.
        for tag in soup.select('script'):
            tag.decompose()
        articles = soup.select('article')
        if len(articles) > 1:
            for article in articles:
                if not article.find('h1'):
                    article.decompose()
        raw_dates.extend(_page_dates(soup))
        container = soup.select_one('#article-view-content-div, [itemprop="articleBody"]:not(meta), .ArticleBody-articleBody, #article-body')
        if container is None:
            container = soup.select_one('article')
        if container is not None:
            body = _body_text(container)
            if not body and container.get('itemprop') == 'articleBody':
                text = container.get_text(' ', strip=True)
                body = text if len(text) <= _MAX_BODY else ''
    if not body:
        body = _structured_body(nodes)
    # Aware datetimes compare by instant, including mixed UTC offsets.
    dates = {at for raw in raw_dates if (at := _publication_time(raw)) is not None}
    return _PublisherArticle(
        published_at=next(iter(dates)).isoformat() if len(dates) == 1 else '',
        date_conflict=len(dates) > 1,
        body=body,
        body_error='' if body else 'article_body_empty' if container else 'article_body_missing',
    )


def _body(html, title, source):
    article = _publisher_article(html, title, source)
    if article.body_error:
        raise ValueError(article.body_error)
    return article.body


def _published_at(html, title, source):
    """Only datePublished for this exact article, never dateModified/fetch time."""
    return _publisher_article(html, title, source).published_at


def _has_date_conflict(item):
    return any('source_date_conflict' in str(getattr(item, field, ''))
               for field in ('speaker_context_diagnostic', 'context_diagnostic'))


def enrich_technical_context(items):
    """At most 3 sources / 20 seconds total, within the workflow cutoff."""
    budget = RuntimeBudget(seconds=20)
    cache = {}
    attempts = 0
    for item in items:
        if _has_date_conflict(item):
            continue
        institutional = needs_institution_context(item.title)
        if not (needs_technical_context(item.title) or institutional):
            continue
        if contextual_excerpt(item) and (not institutional or getattr(item, 'source_body', '')):
            continue
        url = item.url
        key = (url, item.title, item.source)
        if key not in cache:
            if attempts >= 3:
                item.context_diagnostic = 'context_request_limit'
                continue
            attempts += 1

            def fetch_one(item=item, url=url):
                try:
                    resolved = _resolve(url)
                    article = _publisher_article(_fetch(resolved), item.title, item.source)
                    if article.date_conflict:
                        return {'context_url': resolved, 'context_diagnostic': 'source_date_conflict'}
                    if article.body_error:
                        raise ValueError(article.body_error)
                    return {'source_body': article.body, 'context_url': resolved,
                            'source_published_at': article.published_at,
                            'context_fetched_at': datetime.now(UTC).isoformat(), 'context_diagnostic': 'fetched'}
                except (ValueError, requests.RequestException) as exc:
                    logger.warning('news.context_unavailable reason=%s', type(exc).__name__)
                    return {'context_diagnostic': str(exc)[:80] if isinstance(exc, ValueError) else 'fetch_failed'}

            cache[key] = budget.call(fetch_one, seconds=12, fallback=lambda: {'context_diagnostic': 'context_timeout'})
        for field, value in cache[key].items():
            setattr(item, field, value)
        if not _has_date_conflict(item) and getattr(item, 'source_body', ''):
            from src.processors.news_selection import plain_source

            excerpt = contextual_excerpt(item)
            item.context_diagnostic = ('verified_context' if excerpt and excerpt in plain_source(item.source_body)
                                       else 'headline_lead_only' if institutional and excerpt else 'insufficient_context')
        logger.info('news.context_result status=%s', item.context_diagnostic)


def requires_speaker_date(item):
    """A Google headline mirror is discovery, not the original publication date.

    Direct publishers and independent source summaries keep their supplied
    publication timestamps. No fetch/translation state participates in this
    derivation, so dropping a mutable flag cannot bypass the publication gate.
    """
    from src.processors.news_selection import plain_source

    parsed = urlsplit(str(getattr(item, 'url', '') or ''))
    if not (parsed.scheme == 'https' and parsed.hostname == 'news.google.com'
            and parsed.path.startswith('/rss/articles/')):
        return False
    source = plain_source(str(getattr(item, 'source', '') or ''))
    def clean(text):
        text = plain_source(str(text or ''))
        # A renamed source label cannot make a mirrored headline become an
        # independent summary. Strip recognized publisher credits too.
        for label in sorted({source, *_LOOKUP_LABELS} - {''}, key=len, reverse=True):
            text = re.sub(r'(?:\s*[-–—|]\s*|\s+)' + re.escape(label) + r'\s*$', '', text, flags=re.I)
        return canonical_fact(text)
    title = clean(getattr(item, 'title', ''))
    summaries = [clean(getattr(item, key, '')) for key in ('snippet', 'summary')]
    summaries = [text for text in summaries if text]
    return bool(title and (not summaries or all(text == title for text in summaries)))


def _speaker_lookup_supported(item):
    """Do not spend a request on direct URLs that _resolve will always reject."""
    try:
        url = urlsplit(item.url)
        if url.scheme != 'https' or url.username or url.password or url.port not in (None, 443):
            return False
        return url.hostname in _HOSTS or (
            url.hostname == 'news.google.com' and url.path.startswith('/rss/articles/')
            and item.source.casefold() in _LOOKUP_LABELS
        )
    except ValueError:
        return False


def enrich_speaker_context(bundles, *, max_requests=6):
    """Recover identities and original dates within one prioritized budget.

    A name already present in a mirrored title does not waive date verification.
    Identity recovery runs first, preserving useful role-only sources when many
    named reposts compete for the same bounded requests.
    """
    from src.processors.news_selection import plain_source
    from src.processors.speaker_attribution import (
        _SPEECH,
        _named_speech,
        _names,
        context_excerpt,
        needs_speaker_context,
    )

    budget = RuntimeBudget(seconds=30)
    cache = {}
    candidates = []
    for bundle in bundles:
        for item in bundle.items:
            required = requires_speaker_date(item)
            if required:
                item.speaker_date_required = True
            if _has_date_conflict(item):
                item.speaker_context_diagnostic = 'source_date_conflict'
                continue
            title = plain_source(item.title)
            named = _named_speech(title, bundle.person, bundle.person_en)
            needs_identity = not named and needs_speaker_context(item, bundle.person, bundle.person_en)
            if needs_identity or required:
                # "If … Warren Buffett said …" has a full name, but attribution
                # was rejected. A surname match must not put this ahead of actual
                # missing identities. It still gets a body check if budget allows.
                disputed = needs_identity and re.search(
                    _names(bundle.person, bundle.person_en) + r'\s+' + _SPEECH, title, re.I
                )
                if not _speaker_lookup_supported(item):
                    tier = 3  # Local evidence only. Do not defer another speaker's first turn.
                elif needs_identity and not disputed:
                    tier = 0
                else:
                    tier = 1 if named else 2
                # Within a person's tier, a domain-only credit depends on the
                # original date. Named reports with an approved label can wait.
                needs_original = required and item.source.casefold() not in _SOURCE_LABELS
                candidates.append((tier, not needs_original, not needs_identity, bundle, item))
    candidates.sort(key=lambda row: row[:2])
    # Round-robin within priority tiers; one person's many mirrors must not
    # consume all date/identity recovery opportunities for the whole section.
    ordered = []
    for tier in sorted({row[0] for row in candidates}):
        grouped = {}
        for row in candidates:
            if row[0] == tier:
                grouped.setdefault(row[3].person, []).append(row)
        while any(grouped.values()):
            for rows in grouped.values():
                if rows:
                    ordered.append(rows.pop(0))
    candidates = ordered
    for tier, _, date_only, bundle, item in candidates:
        if _has_date_conflict(item):
            continue
        required = requires_speaker_date(item)
        excerpt = context_excerpt(item, bundle.person, bundle.person_en) if not date_only else ''
        has_date = bool(getattr(item, 'source_published_at', ''))
        if excerpt and (not required or has_date):
            item.speaker_source_excerpt = excerpt
            item.speaker_context_diagnostic = 'source_identity_bound'
            continue
        if date_only and has_date:
            continue
        if tier == 3:
            item.speaker_context_diagnostic = ('source_date_unverified:unsupported_publisher' if required
                                               else 'unsupported_publisher')
            continue
        key = (item.url, item.title, item.source)
        if key not in cache:
            if len(cache) >= max_requests:
                item.speaker_context_diagnostic = ('source_date_unverified:request_limit' if required
                                                   else 'context_request_limit')
                continue

            def fetch_one(item=item):
                try:
                    resolved = _resolve(item.url)
                    article = _publisher_article(_fetch(resolved), item.title, item.source)
                    if article.date_conflict:
                        return {'context_url': resolved, 'speaker_context_diagnostic': 'source_date_conflict'}
                    if article.body_error == 'article_title_mismatch':
                        raise ValueError(article.body_error)
                    result = {'context_url': resolved,
                              'source_published_at': article.published_at,
                              'context_fetched_at': datetime.now(UTC).isoformat()}
                    if article.body:
                        result['source_body'] = article.body
                    else:
                        # A verified exact-headline JSON-LD date can establish
                        # freshness even when this publisher's body layout is
                        # unsupported. It never supplies a missing identity.
                        result['speaker_context_diagnostic'] = 'source_date_only'
                    return result
                except (ValueError, requests.RequestException):
                    return {'speaker_context_diagnostic': 'source_context_unavailable'}

            cache[key] = budget.call(fetch_one, seconds=12,
                                    fallback=lambda: {'speaker_context_diagnostic': 'context_timeout'})
        for field, value in cache[key].items():
            if value or field != 'source_published_at':
                setattr(item, field, value)
        if _has_date_conflict(item):
            continue
        if required and not getattr(item, 'source_published_at', ''):
            reason = getattr(item, 'speaker_context_diagnostic', 'date_not_in_source')
            item.speaker_context_diagnostic = 'source_date_unverified:' + reason
        elif not date_only:
            excerpt = context_excerpt(item, bundle.person, bundle.person_en)
            if excerpt:
                item.speaker_source_excerpt = excerpt
                item.speaker_context_diagnostic = 'source_identity_bound'
            elif not getattr(item, 'speaker_context_diagnostic', ''):
                item.speaker_context_diagnostic = 'source_identity_unresolved'
        else:
            item.speaker_context_diagnostic = 'source_date_observed'
        logger.info('news.speaker_context status=%s', item.speaker_context_diagnostic)
