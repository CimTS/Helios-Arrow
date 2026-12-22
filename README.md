# Helios

Helios finds potentially unused helpers and ranks groups of definitions that
could move into a sibling module. It reads Python, JavaScript and GDScript
source locally. The command runs on Linux with Python 3.12 or newer and
uses only the standard library.

## Run a scan

Use the checkout directly, including in an offline environment.

~~~sh
./helios scan ~/project --out /tmp/helios-review
./helios scan ~/game --only 'site/slotchinko/*.js' --project slotchinko --out /tmp/helios-js
./helios scan ~/app --only 'dashboard/*.py' --project aurora --out /tmp/helios-python
./helios scan ~/farm --only 'scripts/**/*.gd' --max-lines 200 --out /tmp/helios-godot
~~~

For a conventional console entry point, run `python3 -m pip install .` in
a virtual environment. Setuptools is a build dependency. Once installed,
`helios scan --help` and `python3 -m helios scan --help` work outside the checkout.

| Option | Default | Meaning |
| --- | --- | --- |
| `--out DIR` | New directory in `/tmp` | External destination printed at completion |
| `--project ID` | Slug of the repository name | Lowercase letters, digits and hyphens, up to 64 characters |
| `--only GLOB` | `**` | Case-sensitive, relative to the repository root. Quote the pattern. `*` stays in one component and `**` spans zero or more components |
| `--max-lines N` | 300 | Analyze extraction options above this many physical lines |
| `--preload-warn-kb N` | 40 | Also analyze files above this many decimal KB, even if short |
| `--top N` | 10 | Retain up to N options per oversized file and propose up to N cards overall |

Helios never imports, builds or tests the code it scans. It runs no project
commands, invokes no Git operations and writes only the three report files in
the output directory. It refuses outputs in the target worktree, including
when scanning a subtree. It rejects linked roots, linked output paths and
multiply linked output files. It skips links, hidden directories, vendor
trees, dependency caches and build outputs. The `kidsminecraft-serv`,
`pi-kids`, `.git` and `.factory` path components are excluded. Helios creates
new directories and reports with owner-only access (`0700` and `0600`, subject
to umask). Reusing a directory preserves its permissions and the modes of
reports it replaces. Use a separate directory per project.

## Read the results

* **report.md** lists file sizes, warnings, possible dead helpers, unused
  imports, ranked cuts, wiring and reasons a file has no card.
* **audit.json** records the selected paths, thresholds, declarations,
  direct calls, references, reads, writes, selectors and resource paths.
  Each seam has inclusive one-based member ranges, a line and byte count,
  the score components and incoming and outgoing dependencies. Counts use
  the complete source lines including original terminators. Gaps between
  members contribute zero bytes. Local reports may contain private names
  and paths. Keep them local.
* **proposed_split_cards.md** contains the best eligible proposal per
  source file in score order. Each ready card describes one cut and its
  acceptance checks. Alternatives stay in the audit to avoid scheduling
  overlapping edits from the same snapshot. Review proposals before copying
  any into a factory backlog. With no eligible cards this file is empty.
  LAF rejects an empty backlog, so only import nonempty results.

Exit code 0 indicates a completed scan, including an empty selection. Code 1
indicates a partial audit with file errors listed in `audit.json`. Code 2
indicates invalid arguments or a filesystem failure. Outputs exclude
timestamps, absolute checkout locations and random identifiers. Repeat with
unchanged input, options and interpreter for byte-identical artifacts.

## How the ranking works

Python uses `ast` to collect module bindings, decorated functions, classes,
methods and direct dependencies. Nested Python functions contribute to their
containing definition. JavaScript uses balanced tokens for ESM declarations,
IIFEs, class and object methods, prototype assignments, arrows, nested
functions and literal DOM selectors. GDScript uses indentation and tokens for
functions, signals, variables, constants, onready node paths, preload resources
and internal calls.

Helios builds a weighted graph between sibling definitions. Calls add 12 and
other direct references add 6. A common state name adds `floor(10 / users)`
and a common selector adds `floor(18 / users)`. Ubiquitous names contribute
zero. Generic host APIs and imported modules alone do not join two groups.
Calls across scopes remain visible on the symbols and at the cut.

The search considers intact definitions, direct caller and callee groups and
intermediate clusters formed by merging the strongest edges first. It skips
overlapping spans and individual callback entry points. Candidates contain
40 to 300 source lines. A class or closure includes its nested definitions
once. The boundary count includes distinct external names, callers, selectors,
resource paths and explicit exports. Cohesion is three times the internal edge
weight divided by the number of joins, rounded down and capped at 42. A
singleton earns zero cohesion points.

~~~text
score = 100 + cohesion + floor(min(lines, 160) / 8)
        - 6 * boundary_count - 3 * writes - 2 * (members - 1)
~~~

Higher is better. Nonpositive scores stay in the audit. Treat these scores
as review priorities. They cannot establish that a refactor preserves behavior.

### Preload and public text

For the 65K muse-glimmer context, Helios reserves space below the approximate
83 KB preload ceiling. **The entire source file plus every detected wiring
file must fit in 75,000 bytes.** Moving a small fragment of a large file
does not reduce the initial preload. The budget covers existing inputs. It
excludes future output bytes, tests run separately and tools invoked by the
eventual implementer.

* For a browser script, Helios checks a sibling `index.html` for its load
  position, a sibling `sw.js` for precaching and `version.js` when referenced
  by the worker, including when scanning the worker itself. Helios resolves
  static script URLs relative to the page or worker, decodes percent escapes
  and treats the scan root as the web root. External URLs and files in other
  directories do not match a sibling by name alone. Dynamically constructed
  URLs still need review.
* For Python under `dashboard/` and for `dashboard_ui.py` itself, Helios
  counts sibling `dashboard_ui.py` and `surface_baseline.json` files as
  compatibility inputs to preserve. In Aurora's layout, the presence of
  `nodes/aurora_nodes/dashboard_ui.py` beside the app's `dashboard/` tree
  identifies the UI assembler. Scans of `dashboard/*.py` then include that
  module and `nodes/tests/surface_baseline.json` when available. Scanning
  the assembler itself also counts the baseline.
* For Godot it recommends wiring the new script through `preload()` or
  `class_name` while keeping scene paths and callbacks intact. Existing
  resources referenced by the source are recorded as dependencies. They
  require no edits in the proposed split.

Helios checks card identifiers, fields, serialized goal size, public text,
150-card count and 256 KiB backlog limit locally. It withholds unsafe entries
and keeps literal selectors and resource strings in the audit. IDs derive
from the project, source path and ordered member names. Re-scan after each
split that changes source or wiring sizes.

### Limits of static evidence

A dead-helper hint requires a private or local definition with no other
identifier mention in selected files of that language. Strings, callbacks,
decorators, known engine hooks, explicit exports and test entry points
suppress findings. Python unused-import hints exclude explicit re-exports,
package initializers and suppressed imports. Side effects, dynamic dispatch,
reflection, scene bindings and users outside the glob still need review.
The JS and GDScript readers are structural. Computed properties, complex
destructuring, unusual syntax and aliases can obscure dependencies. Instance
reads may be normalized to `self` or `this`, and common collection mutations
count as possible writes. Helios never deletes a helper.

## Development checks

~~~sh
python3 -m pytest -q
ruff check src tests
ruff format --check src tests
git diff --check
~~~

Pytest and Ruff are development tools. The integration tests load the actual
LAF parser and Aurora privacy checks from `~/factory-work/laf-lite/src` and
`~/projects/Aurora/nodes` with bytecode writes disabled. Override these roots
with `HELIOS_LAF_SRC` and `HELIOS_AURORA_NODES`. Those tests skip when either
reference tree is missing.
