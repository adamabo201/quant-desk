"""The desk API's contract: an OpenAPI 3.1 document served at GET /api/openapi.json (same login as every /api read).

Hand-written on purpose (stdlib service, no framework to generate it); test_service checks that every route the
Handler serves is here and nothing else is. Versioning: ``VERSION`` is semver. A new route, parameter or body key is
a minor bump; removing or renaming one is a major bump and needs a note in docs/routines/ for the routines that read it.
"""

VERSION = '4.0.0'  # 1.1.0: /api/list kind=analyst_posts; 1.2.0: /api/records; 1.3.0: /api/forecasts, inbox kind=forecasts;
# 1.4.0: /api/desk alphas[].short, alphas[].vs_tbills, intel.news[].score and .why (docs/product/ui-contract.md);
# 1.5.0: /api/export kind=costs|review_calls|ai_ideas_closed|signals with since/until (#2260);
# 1.6.0: GET /api/ratings and POST /api/ingest/ratings (#2478); 1.7.0: /api/ratings record (#2478);
# 1.8.0: GET /api/predmarkets/poly-shadow (#2619); 1.9.0: GET /api/execution/hl-testnet (#2620);
# 1.10.0: GET and POST /api/ingest/llm; llm_header on /api/desk, /api/market_read, /api/research; llm_grades (#2162);
# 2.0.0: GET /api/execution/hl-testnet removed with the retired Hyperliquid testnet mirror (#3024);
# 3.0.0: GET and POST /api/ingest/llm, llm_header and llm_grades removed with the PC local model (#3200 step 3);
# 3.1.0: GET /api/lookup (#2941); 3.2.0: POST /api/lookup/rate and /api/lookup on_demand (#2941 step D);
# 4.0.0: GET /api/vol, /api/tokenized and /api/predmarkets/poly-shadow removed, no page or routine read them (#3630)

ERROR = {'type': 'object', 'required': ['error'], 'properties': {
    'error': {'type': 'string', 'description': 'A fixed code, e.g. bad_query, bad_kind, not_found.'},
    'detail': {'type': 'string'}}}
BODY = {'type': 'object', 'description': 'JSON object; keys are described in docs/product/ui-spec.md and the route summary.'}

FIELDS = {'name': 'fields', 'in': 'query', 'required': False, 'schema': {'type': 'string'}, 'description': (
    'Comma-separated dotted paths (at most 40, six levels deep): only these keys of the body are served, e.g. '
    '`fields=at,agreement,analyst.learning`. A list applies the rest of a path to each of its objects '
    '(`alphas.state`). Paths that match nothing are listed in `_missing`. Combines with `view`.')}


def _param(name, description, schema=None, required=False):
    return {'name': name, 'in': 'query', 'required': required, 'schema': schema or {'type': 'string'},
            'description': description}


def _enum(values):
    return {'type': 'string', 'enum': list(values)}


def _get(summary, params=(), security='read', tag='desk', content='application/json'):
    responses = {'200': {'description': 'OK', 'content': {content: {'schema': BODY if content == 'application/json'
                                                                    else {'type': 'string'}}}},
                 '304': {'description': 'Not modified (If-None-Match matched the ETag).'},
                 '400': {'description': 'Bad query', 'content': {'application/json': {'schema': ERROR}}},
                 '401': {'description': 'No valid credential', 'content': {'application/json': {'schema': ERROR}}}}
    return {'get': {'summary': summary, 'tags': [tag], 'parameters': list(params), 'responses': responses,
                    'security': SECURITY[security]}}


def _export(route):
    route['get']['responses']['503'] = {'description': "A study kind's source cannot be read (`detail` says why)",
                                        'content': {'application/json': {'schema': ERROR}}}
    return route


SECURITY = {
    'none': [],
    'read': [{'analystToken': []}, {'dashboardSession': []}],
    'dashboard': [{'dashboardSession': []}],
    'analyst': [{'analystToken': []}],
    'ingest': [{'ingestToken': []}],
}


def spec(list_kinds=(), detail_kinds=(), export_kinds=(), inbox_kinds=(), desk_views=(), system_views=(),
         inbox_max_bytes=0):
    """The document. The enums come from terminal/service.py's own constants, so they cannot drift from the code."""
    whole = 'One whole body, built by the service; ETag/304 aware. Takes `fields`.'
    market = 'Market and macro data read by the service (terminal/marketdata.py); no account is read.'
    paths = {
        '/healthz': _get('Liveness: deploy source, heartbeat, the trader and account jobs. No login.', security='none',
                         tag='ops'),
        '/health': _get('The same as /healthz, under a path Cloud Run does not reserve (staging reads it). No login.',
                        security='none', tag='ops'),
        '/api/openapi.json': _get('This document.', tag='ops'),
        '/api/desk': _get('The desk: accounts, sleeves (alphas), plan, agreement, analyst record, intel. '
                          'Each `alphas[]` row serves `name`, `short` (one table, lab/desk/alphas.py) and `vs_tbills` '
                          '{fill_return, cash_return, excess, days, as_of, source, basis, reason}: the fill return against '
                          'FRED DTB3 T-bills accrued actual/365 by the drift job, null without a record. `intel.news[]` is '
                          'ordered by its served `score` (lab.desk.regime.news_score) with `why`. `accounts.positions_index` is '
                          'canonical for P&L and mark. ' + whole,
                          [_param('view', '`core`: the 30 s poll\'s cut (no history lists).', _enum(desk_views)),
                           FIELDS]),
        '/api/pulse': _get('Heartbeat, account totals, open P&L, recent events, next session. ' + whole, [FIELDS]),
        '/api/research': _get('Research leaderboard and the forecast feed\'s provenance. ' + whole, [FIELDS]),
        '/api/system': _get('Jobs, sources, reconciliation, journal health. ' + whole,
                            [_param('view', '`sources`: the data sources table only.', _enum(system_views)), FIELDS]),
        '/api/market_read': _get('Regime score and components, sectors, today\'s catalysts, sentiment. ' + whole,
                                 [FIELDS]),
        '/api/list': _get('One paged list, newest first: {kind, items, offset, limit, total, more}.', [
            _param('kind', 'Which list.', _enum(list_kinds), required=True),
            _param('offset', '0..5000', {'type': 'integer', 'minimum': 0, 'maximum': 5000}),
            _param('limit', '1..200, default 50', {'type': 'integer', 'minimum': 1, 'maximum': 200}),
            _param('exclude', 'kind=activity: comma-separated activity kinds to drop, e.g. scan.'),
            _param('symbol', 'kind=fills: one symbol (BTCUSD matches BTC/USD).'),
            _param('since', 'kind=fills|orders|kalshi_orders: ISO time or date; rows at or after it.')]),
        '/api/detail': _get('One detail: the full next-session plan, an experiment\'s curves, a forward benchmark.', [
            _param('kind', 'Which detail.', _enum(detail_kinds), required=True),
            _param('name', 'kind=experiment|forward_benchmark: the experiment or sleeve name.')]),
        '/api/export': _export(_get(
            'One list as a CSV attachment, newest first. fills|orders|positions|trades: the /api/list rows, up to 5000. '
            'The own-data study kinds, every row in the range (more than 20000 is a 400 `too_many_rows`; a source that '
            'cannot be read is a 503 `source_unavailable` with its reason): `costs` one row per ledger fill '
            '(lab.accounting.costs.fill_costs: id, venue, account, symbol, side, at, tag, qty, notional, owners as [strategy, '
            'fraction] pairs, fee, fee_basis, fee_model, impact, shortfall, shortfall_status, delay, fill_record; time '
            '`at`); `review_calls` the scored analyst position calls on rule-sleeve holdings (lab.analyst.review_calls: at, '
            'symbol, verdict, held, model, why, return_pct, held_lost, session; time `at`, the post); `ai_ideas_closed` '
            'the AI-ideas sleeve closed ideas as accounts.ai_ideas.closed, every one the journal keeps (time '
            '`exited_at`); `signals` scanner signals with resolved_at set (scanners.sqlite signals, meta as JSON; time '
            '`resolved_at`).', [
                _param('kind', 'Which list.', _enum(export_kinds), required=True),
                _param('symbol', 'kind=fills: one symbol.'),
                _param('since', 'kind=fills|orders and the study kinds: ISO time or date (UTC without an offset); rows at '
                                'or after it.'),
                _param('until', 'The study kinds only: ISO time or date; rows before it (exclusive).')],
            content='text/csv')),
        '/api/forecasts': _get('The forecast copy the bot serves (forecasts and last_review, as stored), to edit and post back '
                               'with POST /api/inbox?kind=forecasts.'),
        '/api/execution': _get('Execution quality analytics: slippage percentiles, latency breakdown and price improvement.', [
            _param('venue', 'Optional venue filter.'), _param('alpha', 'Optional alpha filter.'),
            _param('limit', 'Max fills to analyze (default 500).')]),
        '/api/records': _get('The desk database\'s append-only records (ADR 0028): every stream with its rows, or one '
                             'stream\'s records newest first, paged by next.', [
            _param('stream', 'e.g. activity, valuations, fill_splits, analyst/history; omit for the list of streams.'),
            _param('since', 'ISO time: records at or after it.'),
            _param('before', 'The next value of the previous page.', {'type': 'integer'}),
            _param('limit', '1-500, default 100.', {'type': 'integer'})]),
        '/api/wiki': _get('The project wiki (docs/wiki/*.md in the repo, read-only): without a query the pages '
                          '{at, pages[{name, title, path, updated}]}, Home first; with `page` one page '
                          '{name, title, path, updated, markdown}. `updated` is the file modified time (UTC). Only '
                          '.md files under docs/wiki are served; anything else is 404.', [
            _param('page', 'A page name from the list, e.g. Home or Sessions/2026-11-09 (no extension, no `..`).')]),
        '/api/markets/cross': _get('Every crypto venue\'s mid, spread, funding and basis for one coin.', [
            _param('symbol', 'Coin, default BTC.'), _param('range', 'Chart range, default 1D.')], tag='market'),
        '/api/bars': _get('OHLC bars with ATR. ' + market, [
            _param('symbol', 'Ticker.', required=True), _param('tf', 'Bar size, default 1Hour (e.g. 1Day).'),
            _param('limit', 'Bars, default 300.', {'type': 'integer'}),
            _param('range', '1D, 5D, 1M, 3M, 6M, YTD, 1Y or 5Y: sets tf and limit and adds markers, levels, catalysts.'),
            _param('compare', '1 adds the benchmark (SPY, QQQ for SPY; BTC/USD, ETH/USD for BTC) with range.')], tag='market'),
        '/api/quotes': _get('Latest quotes. ' + market, [_param('symbols', 'Comma-separated tickers.')], tag='market'),
        '/api/equity': _get('Account equity curve.', [_param('period', 'Default 1D: 1D, 1W, 1M, 3M or ALL (daily from the first recorded day).'), _param('venue', 'alpaca (default), okx, bybit, kalshi or total (the accounts added, daily only).')], tag='market'),
        '/api/earnings': _get('Next report date, timing and estimate. ' + market,
                              [_param('symbols', 'Comma-separated tickers.')], tag='market'),
        '/api/filings': _get('Price-moving SEC filings. ' + market, [
            _param('symbols', 'Comma-separated tickers.'), _param('days', 'Lookback, default 7.', {'type': 'integer'})],
            tag='market'),
        '/api/kalshi/candles': _get('One Kalshi market\'s candles.', [
            _param('ticker', 'Market ticker.', required=True),
            _param('interval', 'Minutes per candle.', {'type': 'integer'}),
            _param('days', 'Lookback in days.', {'type': 'number'})], tag='market'),
    }
    for route, summary in (('fuel', 'Energy prices'), ('nowcasts', 'Cleveland Fed CPI and PCE nowcasts'),
                           ('fed', 'FOMC clock and Board remarks'), ('auctions', 'Treasury auctions'),
                           ('prints', 'CPI, PCE, PPI, payrolls, unemployment, retail sales, claims'),
                           ('rates', 'Yields, curve, real yield, breakevens, credit spreads'),
                           ('liquidity', 'Liquidity board'), ('expectations', 'Expectations board'),
                           ('labor', 'Labor board'), ('consumer', 'Consumer board'),
                           ('conditions', 'Financial conditions board'), ('industry', 'Industry board'),
                           ('macro', 'Macro drivers of live sleeves and ranked unusual readings'),
                           ('dollar', 'Dollar, oil, gas, copper, ECB'), ('credit', 'Credit board'),
                           ('growth', 'Growth board with Polymarket recession markets'),
                           ('releases', 'The past week\'s releases with Kalshi settlement figures')):
        paths[f'/api/{route}'] = _get(f'{summary}. {market}', tag='market')
    paths['/api/markets/board'] = _get(  # the Markets boards (lab/desk/markets/): last background build, with status
        'CoinMarketCap-style board: rank, price, 1h/24h/7d change, market cap, volume, 7d spark, held. ' + market, [
            _param('universe', 'book, crypto (default), stocks or kalshi (not served yet).',
                   _enum(('book', 'crypto', 'stocks', 'kalshi'))),
            _param('limit', '50 (default), up to 100.', {'type': 'integer', 'minimum': 1, 'maximum': 100})],
        tag='market')
    paths['/api/markets/movers'] = _get('Cross-asset movers: last, change and z-score against 20-day volatility. '
                                        + market, tag='market')
    paths.update({
        '/api/evidence': _get('What the desk holds about one position, sleeve, order, verdict or market, with sources.',
                              [_param('kind', 'position, sleeve, order, verdict or market.', required=True),
                               _param('id', 'Its id.', required=True)], security='dashboard'),
        '/api/notifications': _get('Stored notification events, paged.', [
            _param('cursor', 'From the previous page.'), _param('limit', '1..200, default 50', {'type': 'integer'}),
            _param('category', 'Default all.', _enum(('orders', 'system', 'all')))],
            security='dashboard'),
        '/api/journal': _get('Realized P&L calendar for a month, or one day\'s trades and fills.', [
            _param('month', 'YYYY-MM (default this UTC month).'), _param('day', 'YYYY-MM-DD (not with month).'),
            _param('tz', 'Where days are cut, default UTC.', _enum(('UTC', 'Asia/Jerusalem', 'America/New_York')))],
            security='dashboard'),
        '/api/ratings': _get('Quant Desk ratings (#2478): the newest Overweight / Neutral / Underweight rating per name '
                             '(rating, conviction, target_pct, thesis, bear_case, catalysts, refs, street summary, '
                             'model, prompt_version, age_days, stale), counts by rating, the agreement with the '
                             'Street and ``record``: the desk\'s and the banks\' calls scored alike at 1, 3, 6 and 12 '
                             'months against SPY or BTC after stressed costs (lab.ratings.scorecard; status pending '
                             'before its first run). A model view, not advice; paper only.'),
        '/api/lookup': _get('The desk\'s view on one ticker, held or not (#2941, lab.desk.lookup): label, symbol, '
                            'in_universe, name, sector, rating (the newest stored document with age_days and stale, or '
                            'null), action (code, text, rank, of and would while the sleeve is off: what the ai-ratings '
                            'sleeve does at the next session, from the trader\'s own selection), position (owners, '
                            'shares), decisions (the newest day\'s decision records, or not recorded with the reason), '
                            'on_demand (the newest on-demand rating, display only, and today\'s cap, used, left and '
                            'eligible with its reason); each part with its source and as_of. A model view, not advice; paper only.',
                            [_param('symbol', 'One ticker, e.g. NVDA or BTC/USD.', required=True)]),
        '/api/lookup/rate': {'post': {
            'summary': '"Rate this now" (#2941 step D): one US stock outside the ratings book rated by the production '
                       'rater\'s prompt and check (ops.jobs.ratings_fallback.rate_now), at most '
                       'RATINGS_ON_DEMAND_PER_DAY (5) calls a UTC day, the daily LLM budget checked before the call. '
                       'Display only: kept apart from the book (lab.ratings.on_demand), never traded; /api/lookup '
                       'serves it as on_demand. The owner\'s session cookie only, same origin, its X-CSRF-Token; '
                       'viewers, guests, Basic and the tokens are refused. Off under STAGING=1.',
            'tags': ['desk'], 'security': SECURITY['dashboard'],
            'requestBody': {'required': True, 'description': 'Exactly {"symbol": "<TICKER>"}.',
                            'content': {'application/json': {'schema': BODY}}},
            'responses': {'200': {'description': 'Rated and kept ({stored, rating, label, cost_usd, cap, used, left, '
                                                 'day})', 'content': {'application/json': {'schema': BODY}}},
                          '400': {'description': 'Bad body, query or symbol', 'content': {'application/json': {'schema': ERROR}}},
                          '401': {'description': 'No owner session'},
                          '403': {'description': 'Not the owner, a foreign origin or a bad CSRF value'},
                          '409': {'description': 'In the ratings book, or another rating is running'},
                          '422': {'description': 'No price history, or the answer broke the rating contract'},
                          '429': {'description': 'Today\'s cap is used, or the daily LLM budget would be passed'},
                          '502': {'description': 'The model call failed'},
                          '503': {'description': 'Off (cap 0), no model key, or staging'}}}},
        '/api/ingest/ratings': {'post': {
            'summary': 'The owner PC nightly ratings push ({"ratings": [...]}, each checked by '
                       'lab.ratings.schema.validate and stored in the desk database). It places no order.',
            'tags': ['analyst'], 'security': SECURITY['ingest'],
            'requestBody': {'required': True, 'description': 'JSON, at most 600,000 bytes and 200 ratings.',
                            'content': {'application/json': {'schema': BODY}}},
            'responses': {'200': {'description': 'Stored ({stored, already_held, refused[]})',
                                  'content': {'application/json': {'schema': BODY}}},
                          '401': {'description': 'Ingest token required'},
                          '413': {'description': 'Too large or empty'},
                          '422': {'description': 'Malformed batch, or every rating refused',
                                  'content': {'application/json': {'schema': BODY}}}}}},
        '/api/inbox': {'post': {
            'summary': 'The routines\' posts: the desk analyst\'s brief, ideas or reviews, and the forecaster\'s forecasts '
                       '({forecasts, last_review}, into the desk database; applied at the next scanner cycle). It '
                       'places no order.',
            'tags': ['analyst'], 'security': SECURITY['analyst'],
            'parameters': [_param('kind', 'What is posted.', _enum(inbox_kinds), required=True)],
            'requestBody': {'required': True, 'description': f'JSON, at most {inbox_max_bytes} bytes (forecasts: '
                            '1,200,000); schema in docs/product/analyst-playbook.md, forecasts in lab/forecasts/PLAYBOOK.md.', 'content': {'application/json': {'schema': BODY}}},
            'responses': {'200': {'description': 'Stored', 'content': {'application/json': {'schema': BODY}}},
                          '400': {'description': 'Invalid', 'content': {'application/json': {'schema': ERROR}}},
                          '401': {'description': 'Analyst token required'},
                          '413': {'description': 'Too large or empty'}}}},
    })
    return {
        'openapi': '3.1.0',
        'info': {'title': 'Quant Desk API', 'version': VERSION, 'description': (
            'Read-only JSON API of the paper/demo research desk, plus the analyst inbox. Use it instead of scraping '
            'the UI or asking a model to compute what the service already holds. Bodies are gzipped on request and '
            'carry an ETag (send If-None-Match). Prefer `fields` on the whole-body routes: /api/desk is ~450 KB.')},
        'servers': [{'url': 'https://example.com'}],
        'tags': [{'name': 'desk'}, {'name': 'market'}, {'name': 'analyst'}, {'name': 'ops'}],
        'paths': paths,
        'components': {'securitySchemes': {
            'analystToken': {'type': 'http', 'scheme': 'bearer', 'description': 'DESK_ANALYST_TOKEN: every GET /api/* '
                             'except evidence, notifications and journal, and POST /api/inbox.'},
            'ingestToken': {'type': 'http', 'scheme': 'bearer', 'description': 'DESK_INGEST_TOKEN: POST '
                            '/api/ingest/ratings only.'},
            'dashboardSession': {'type': 'apiKey', 'in': 'cookie', 'name': '__Host-desk_session',
                                 'description': 'The dashboard sign-in (docs/operations/auth.md).'}}},
    }
