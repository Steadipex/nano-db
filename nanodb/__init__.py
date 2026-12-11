"""NanoDB: educational relational database engine."""
from .engine import Database, Result
from .errors import NanoDBError, SQLError, ConstraintError, StorageError
__version__ = '1.0.0'
__all__ = ['Database','Result','NanoDBError','SQLError','ConstraintError','StorageError']
