# mesamap

A live, navigable **UML class diagram** of your Mesa (or any Python) agent-based model, generated from the source.

Point it at a folder; it parses your code (nothing is executed), opens the diagram in your browser, and
redraws it whenever you save a file. Standard library only: nothing to install besides the package.

```
uv sync                   # from this folder
uv run mesamap path/to/your/model
```

Try it on the bundled demo: `uv run mesamap examples/wolf_sheep`
(or `uv run python -m mesamap path/to/your/model`).

## Local installation and updates

Mesamap is pure Python (Python 3.9+) with no runtime dependencies, so it does not need native compilation.

To run the latest code directly from a synced checkout:

```
git pull
uv sync
uv run mesamap path/to/your/model
```

To install a `mesamap` command that you can run from anywhere, linked to the checkout:

```
uv tool install --editable .
mesamap path/to/your/model
```

The editable install uses the files in the checkout, so source updates take effect after `git pull`. If your
shell cannot find `mesamap`, run `uv tool update-shell` and reopen the terminal.

To build and install a standalone wheel instead:

```
uv build --wheel
uv tool install --force dist/mesamap-0.3.0-py3-none-any.whl
```

Install the wheel produced in `dist/` (its versioned filename may change). Rebuild and reinstall it after syncing
updates; unlike the editable install, the wheel does not track the checkout.

## Preview

![mesamap toolbar and Wolf–Sheep class diagram](docs/images/wolf-sheep-toolbar.png)

## The diagram

Drawn the way a UML tool draws it:

* **Class boxes** with a name compartment and a methods compartment (fields stay out of the boxes; they appear
  as associations and in the side panel). Concrete classes are yellow, abstract classes (`ABC`,
  `@abstractmethod`) grey and italic, framework classes (`mesa.Agent`, `mesa.Model`, `mesa.space.MultiGrid`, ...)
  dashed. Agents and the model carry a stereotype and a coloured edge.
* **Inheritance on top**: parents above children, hollow triangle, and all subclasses of one parent hang off
  a single shared line.
* **Associations** from typed fields, with `+role` name and multiplicity at the arrow end:
  `sheep: list[Sheep]` gives `+sheep 0..*`, `Optional[X]` gives `0..1`, a plain `X` gives `1`.
  A filled diamond marks **composition**.
* **Right-angle routing** with edges that run between the boxes, not through them.
* Optional extra relations (off by default): *Creates*, *Calls*, *Accesses* between classes.
* **Display > Private methods**: also list `_name` and dunder methods other than `__init__`.

## Navigating

* Scroll to zoom, drag to pan, **Fit** to see everything.
* **Soft light** switches to a muted, ISE-inspired light palette; turn it off to follow your system appearance. The default light palette uses Inter and a slate-and-blue color scheme. The choice is remembered.
* The toolbar groups workspace status, search and display filters, and diagram actions. **Refresh** re-syncs the latest server snapshot; source edits continue to update live.
* **Minimap** shows the current graph and viewport; click or drag in it to navigate, or focus it and use arrow keys. Minimize it with the minus button.
* Drag the divider beside the details panel to resize it; focus the divider and use arrow keys to adjust it precisely.
* **Click a class**: neighbours stay, the rest fades; the details panel summarizes fields, methods and relations in
  collapsible sections. Methods are open by default; their source loads on demand. Relation sections show call sites,
  while method and field usage sections show what each member calls, creates, reads or writes. Quick actions can focus
  the class, show its neighbours, hide it, copy its name, or open its source. Restore hidden classes from the toolbar.
* **Click a method row**: its relations and its source. Click an arrow: the association or call sites behind it.
* **Source preview** includes Python syntax highlighting and line numbers, with a **Copy source** action.
* **Double-click** a class to focus on it and its neighbours.
* **Search** (`/`) matches class, method and field names. The **Relations** menu toggles relationship types; **Display** toggles class roles and private methods.
* **Export SVG** saves the current diagram as a standalone figure (for papers or an ODD document).
* **Live**: save a file and the diagram updates; changed classes flash. A file with a syntax error is reported in
  the footer while the last good version stays on screen.
* Locations link to your editor: `--editor vscode|cursor|vscodium|positron`.

## How honest is it?

Nothing is guessed silently. Everything that comes from a heuristic is marked **inferred** (blue lines, tags in the panel):

* `self.model` inside an agent is assumed to be the project's only `Model` class (Mesa sets that attribute for
  you, so it is not visible in your code). Annotate `model: MyModel` to make it resolved.
* **Composition** (diamond) is guessed from "the owner creates it in `__init__`" (`self.x = X()`, or a list built
  from `X(...)`). The code itself never says "composition".
* Multiplicity of an un-annotated field comes from how it is built (`[X(...) for ...]` is `0..*`).

Limits of static analysis: dynamic Python (`getattr`, monkey-patching, untyped containers such as
`for a in self.model.agents`) cannot be followed. The more you annotate, the sharper the diagram.
Module-level functions and modules do not appear on the canvas (they remain reachable from the panel).

## Options

```
mesamap [PATH] [--port 8765] [--host 127.0.0.1] [--no-browser]
        [--exclude DIR ...] [--editor vscode] [--export graph.json]
```

`--export` writes the semantic graph as JSON (nodes, class-level relations with call sites, method-level
`sid`/`tid` endpoints, relations inside classes under `intra`, associations under `assocs`) and exits.
Virtual environments are skipped automatically (by `pyvenv.cfg`/`conda-meta`); use `--exclude` for other folders.

## The code

* `mesamap/analyzer.py`: two-pass static analysis. Pass 1 parses each file once (cached by mtime); pass 2 resolves
  names across files, infers types, associations and relations.
* `mesamap/static/layout.js`: the layout engine. Layered placement (inheritance decides the layers), crossing
  reduction, coordinate assignment, orthogonal routing with shared inheritance buses. Pure geometry, no
  dependencies; tested with `node tests/layout.test.js`.
* `mesamap/static/index.html`: the SVG renderer, side panel and live updates.
* `mesamap/server.py`: tiny HTTP server with a file watcher and server-sent events.

Inter is bundled locally under the SIL Open Font License, so the browser UI does not need an external font service.

Python 3.9+. Tests: `uv run pytest tests` and `node tests/layout.test.js`.
