"""Exception types used across the system."""


class TradebotError(Exception):
    """Base class for all tradebot errors."""


class ConfigError(TradebotError):
    """The configuration file is missing, unreadable or invalid."""


class UnapprovedOrderError(TradebotError):
    """An order reached a broker without a genuine, unused risk approval."""
