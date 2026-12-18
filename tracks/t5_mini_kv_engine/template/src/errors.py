"""Frozen exception hierarchy for MiniKVEngine."""


class KVError(Exception):
    """Base exception for all MiniKVEngine errors."""


class ConflictError(KVError):
    """Raised when a transaction encounters a write-write conflict on commit."""


class CorruptionError(KVError):
    """Raised when a WAL frame or SSTable file fails integrity validation."""


class TransactionClosedError(KVError):
    """Raised when operating on a transaction that is already closed."""
