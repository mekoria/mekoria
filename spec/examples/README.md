# Examples

| Path | Contents |
|---|---|
| `*.json` | One valid record of each type |
| [`export/`](export/) | The manifest and tree file of a filtered export that holds those 8 records of a cell that has 15 |
| [`golden-bag/`](golden-bag/) | A whole export with content: a BagIt bag with records and an OCFL storage root |

The names, addresses and numbers in the examples are invented.

## The golden bag

The bag is a full export of a small cell. A company quotes a price, its
customer asks by email for a shorter delivery time, and the company sends a
new quote.

| Document | Versions | Content state ([spec 6.6](../spec.md#66-content-states)) |
|---|---|---|
| `見積書_v3.xlsx`, in OneDrive | Two, both with this file name | *verified* |
| An email, in ISO-2022-JP as it was sent. It has no file name, so its file in the bag is named `content`. | One | *verified* |
| `見積書_v3.xlsx`, as the attachment of the email that sent it | One, with the same bytes as the second version in OneDrive | *verified* |
| `最新版_修正.docx`, in OneDrive | Three. The cell kept only a fingerprint of the first two, and copied the bytes of the second later. | *fingerprint only*, *verified*, *verified* |
| `tools/price.py`, in git | One, which the record points to | *unverified external* |
| `顧客名簿.csv`, in OneDrive | One, destroyed under a retention policy | *intentionally destroyed* |

The other records:

- Tanaka has two Person records, because both OneDrive and the mailbox show
  this person. An Event read from a Source names the Persons and the Documents
  of that Source.
- One Edge says that the second quote is derived from the first. Another says
  that the attachment is a duplicate of the second quote.
- The third Edge is wrong. A rule took the Word file for one made from the quote,
  because both are in one folder. A `relabeled` Event says that Tanaka withdrew
  the Edge ([spec 3.4](../spec.md#34-labels)), and a Decision gives the reason.
- The other Events include the sending of the attachment and a `relabeled` Event
  that places a hold on the quote in OneDrive. The hold covers both versions of
  that Document. It does not cover the attachment, which is another Document.
- An `embedded` Event says that Sato had the cell copy the second version of the
  Word file ([spec 4.5](../spec.md#45-event)). The Version still has the
  `fingerprint` pointer that it was written with. The third version was
  embedded before it, so in the OCFL object `v1` holds the third version and
  `v2` the second.
- Two Decisions are about the second quote. One has a stated reason. The other
  has an inferred reason, with the customer's email and the first quote as
  evidence. Software does not know when that decision was made, so its
  `occurred_at` is that of the second quote.
- The Tombstone records that a retention job destroyed the customer list. It
  names Sato, who is responsible for the retention policy.

The files are in directories named by each Document's `id`. The `inventory.json`
there gives the `id` of the Version that each file belongs to. The second quote is
at:

```
golden-bag/data/ocfl/9dbd/2303/9dbd2303-9e47-509f-aadb-9f9a0272f6fe/v2/content/見積書_v3.xlsx
```

Do not edit the bag by hand, because its manifests hold a checksum of every
file. [`../../python/tests/golden_bag.py`](../../python/tests/golden_bag.py)
builds it, with the same bytes every time. After a change to the spec that
changes the bag, run this from `python/`:

```sh
uv run python tests/golden_bag.py
```

The tests in `test_golden_bag.py` build the bag again and compare it with this
one. They also check it with two tools that Mekoria did not write: the
`bagit` Python library for the bag, and
[rocfl](https://github.com/pwinckles/rocfl) 1.7.0 for the OCFL objects and
their directories. CI installs rocfl. Elsewhere, the rocfl test is skipped if
rocfl is not installed.
