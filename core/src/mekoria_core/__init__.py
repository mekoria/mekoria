"""The store of one Mekoria cell.

    from mekoria_core import Store, create_store

`create_store` makes the tables in a database, once. `Store` adds records to them
and reads them.
"""

from mekoria_core.store import RunResult, Store, create_store

__all__ = ["RunResult", "Store", "create_store"]
