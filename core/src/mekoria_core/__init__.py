"""The store of one Mekoria cell.

    from mekoria_core import Store, create_store

`create_store` makes the tables in a database, once. `Store` adds records to them,
reads them and exports them. It can also keep the content of Versions, encrypted, in a
directory, and destroy it. `Reader` reads them as one person may see them, by the
access lists of the sources.
"""

from mekoria_core.reader import Principal, Reader
from mekoria_core.store import RunResult, Store, create_store

__all__ = ["Principal", "Reader", "RunResult", "Store", "create_store"]
