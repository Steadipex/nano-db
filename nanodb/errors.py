class NanoDBError(Exception):
    """Base class for database errors."""

class SQLError(NanoDBError):
    pass

class ConstraintError(NanoDBError):
    pass

class StorageError(NanoDBError):
    pass
