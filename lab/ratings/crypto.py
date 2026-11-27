"""The rated coins (#2478): a fixed list, changed only by PR. Each is worth at least $10B, is not a stablecoin or a meme
coin, and trades spot on Coinbase. Rated and scored against BTC; never traded while the crypto sleeves are paused
(ADR 0025)."""

COINS = ('BTC', 'ETH', 'SOL', 'XRP', 'ADA', 'AVAX', 'LINK', 'DOT', 'LTC', 'BCH')
SYMBOLS = tuple(f'{coin}/USD' for coin in COINS)  # the ``lab.data.loaders.bars`` and Alpaca spelling
BENCHMARK = 'BTC/USD'
