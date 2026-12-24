"""The store of one Mekoria cell.

    from mekoria_core import Store, create_store

`create_store` makes the tables in a database, once. `Store` adds records to them,
reads them and exports them. It can also keep the content of Versions, encrypted, in a
directory, and destroy it. `Reader` reads them as one person may see them, by the
access lists of the sources. `Texts` finds the file that a sent copy was made from.
`restore_store` makes the store of a cell again, from its exports and a copy of the
directory of its content.
"""

from mekoria_core.reader import Principal, Reader
from mekoria_core.restore import Restored, restore_store
from mekoria_core.store import RunResult, Store, create_store
from mekoria_core.texts import Candidate, Reading, Texts

__all__ = [
    "Candidate",
    "Principal",
    "Reader",
    "Reading",
    "Restored",
    "RunResult",
    "Store",
    "Texts",
    "create_store",
    "restore_store",
]
