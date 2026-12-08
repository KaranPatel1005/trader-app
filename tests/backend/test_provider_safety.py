import re

import pytest

from backend.market.fake import FakeProvider
from backend.market.provider import MarketDataProvider

FORBIDDEN = re.compile(r"order|place|cancel|modify|trade|position|portfolio|holding|margin|fund|basket|gtt", re.I)


@pytest.mark.parametrize("cls", [MarketDataProvider, FakeProvider])
def test_provider_exposes_prices_only(cls):
    public = {n for n in dir(cls) if not n.startswith("_")}
    assert public == {"get_ltp", "get_quote", "get_intraday_candles"}
    assert not [n for n in public if FORBIDDEN.search(n)]
