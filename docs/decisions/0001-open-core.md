---
status: accepted
date: 2026-12-15
---

# Open core: what is open, what is proprietary, and the rules that bind us

Mekoria's promise is that the vendor cannot exploit the customer's data. A
promise the customer cannot check is worth little, so the code that backs the
promise has to be open. We open-source everything a customer needs to **read**
their data, **keep running**, **verify our claims** or **leave**. We charge for
whatever saves them work.

## Open (Apache 2.0)

- Data formats and label definitions (the spec)
- Knowledge store engine
- Core triage and lineage logic: content matching, diffs, version history
- Key handling, policy checks, update-signature verification
- Connector SDK and basic connectors: email, file server, git
- Export and import tools

## Proprietary

- Enterprise connectors: ringi systems, SAP, electronic order exchange, Teams,
  an Outlook pre-send add-in, misdelivery-prevention tools
- Triage rule packs: Japanese filename habits, Excel heuristics, scanned fax
  reading, industry templates
- Apps: review queue, search, decision log, fallback playbooks
- Vendor control plane: release distribution, fleet console, licensing
- Group hub and federation, compliance reports, single sign-on

## Self-binding rules

- An expired license slows the system to read-only. It never shuts anything
  down, and the core never asks our servers for permission to run.
- Proprietary parts may only write the open formats. They add no hidden fields.
- Every proprietary release becomes open source automatically after a fixed
  period of at most 4 years, in the style of the Business Source License.
- Dependencies point from proprietary code to open code only. This repository
  builds and runs with no proprietary code present.
- Contributions come in under the Developer Certificate of Origin, not a
  contributor license agreement. Contributors keep their copyright, and the
  company gets no rights over a contribution beyond those of any other
  licensee.
- Anyone who has a released version may keep using, changing and sharing it
  under Apache 2.0, and that copyright grant cannot be revoked. Apache 2.0
  does not stop anyone, the company included, from shipping a later version
  under other terms. If that happens, customers and contributors can continue
  from the last open release.

## Considered options

**AGPL for the core runtime.** AGPL would stop a competitor from hosting a
closed fork. We chose Apache 2.0 because many corporate legal teams ban AGPL
software, and the customers we build for install Mekoria in their own
environment. The time-delayed opening of proprietary releases covers part of
what AGPL would have given. Apache 2.0 code can later be combined into an
AGPLv3 work, so this choice can be tightened later. It cannot be undone for
versions already released.
