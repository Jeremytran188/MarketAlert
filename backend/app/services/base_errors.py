from websockets.exceptions import WebSocketException

from ..providers.base import MarketError


def feed_error(error):
    return isinstance(error, (ConnectionError, TimeoutError, OSError, WebSocketException, MarketError,
                              ValueError, KeyError, TypeError))
