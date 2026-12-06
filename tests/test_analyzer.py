from pathlib import Path

from mesamap.analyzer import Analyzer

DEMO = Path(__file__).resolve().parent.parent / "examples" / "wolf_sheep"


def graph():
    a = Analyzer(DEMO)
    a.refresh(force=True)
    return a.graph


def nodes(g):
    return {n["data"]["id"]: n["data"] for n in g["nodes"]}


def edges(g):
    return {(e["data"]["kind"], e["data"]["source"], e["data"]["target"]): e["data"] for e in g["edges"]}


def test_roles_and_inheritance():
    g = graph(); n = nodes(g); e = edges(g)
    assert n["c:model:WolfSheep"]["role"] == "model"
    assert n["c:agents:Wolf"]["role"] == "agent"          # via Animal -> mesa.Agent
    assert ("inherits", "c:agents:Wolf", "c:agents:Animal") in e
    assert ("inherits", "c:agents:Animal", "x:mesa.Agent") in e


def test_field_types_come_from_annotations_defaults_and_constructors():
    g = graph(); n = nodes(g)
    fields = {f["name"]: f["type"] for f in n["c:model:WolfSheep"]["fields"]}
    assert fields["width"] == "int"                    # from default value
    assert fields["sheep"] == "list[Sheep]"           # from annotation
    assert fields["grid"] == "MultiGrid"              # from constructor
    energy = {f["name"]: f["type"] for f in n["c:agents:Animal"]["fields"]}["energy"]
    assert energy == "float | None"                   # from parameter annotation


def test_model_access_is_flagged_inferred():
    e = edges(graph())
    acc = e[("accesses", "c:agents:Sheep", "c:model:WolfSheep")]
    assert acc["confidence"] == "inferred"             # self.model is a heuristic
    assert {s["to"] for s in acc["sites"]} >= {"WolfSheep.sheep_gain"}


def test_typed_access_is_resolved():
    e = edges(graph())
    assert e[("accesses", "c:agents:Sheep", "c:agents:Grass")]["confidence"] == "resolved"
    assert ("calls", "c:agents:Wolf", "c:agents:Animal") in e  # super().step()


def test_cross_module_function_call_and_creation():
    e = edges(graph())
    assert ("calls", "c:agents:Animal", "f:utils:random_energy") in e
    assert ("instantiates", "c:model:WolfSheep", "c:agents:Grass") in e
    assert ("instantiates", "c:model:WolfSheep", "x:mesa.space.MultiGrid") in e


def test_syntax_error_keeps_last_good_graph(tmp_path):
    (tmp_path / "a.py").write_text("class A:\n    def f(self) -> int:\n        return 1\n")
    an = Analyzer(tmp_path)
    an.refresh(force=True)
    assert "c:a:A" in nodes(an.graph)
    (tmp_path / "a.py").write_text("class A(:\n")
    an.refresh(force=True)
    assert "c:a:A" in nodes(an.graph) and an.graph["errors"]


def test_changed_nodes_are_reported(tmp_path):
    (tmp_path / "a.py").write_text("class A:\n    pass\n")
    an = Analyzer(tmp_path)
    an.refresh(force=True)
    (tmp_path / "a.py").write_text("class A:\n    pass\n\nclass B(A):\n    pass\n")
    changed_graph, changed = an.refresh()
    assert changed_graph and "c:a:B" in changed


def test_method_level_relations_inside_a_class():
    g = graph()
    intra = {(i["kind"], i["sid"], i["tid"]) for i in g["intra"]}
    assert ("calls", "c:agents:Animal.step", "c:agents:Animal.move") in intra          # self.move()
    assert ("accesses", "c:agents:Animal.move", "c:agents:Animal#energy") in intra      # self.energy -= 1
    assert ("accesses", "c:agents:Wolf.hunt", "c:agents:Animal#energy") in intra        # inherited field
    # inside-class relations must not leak into the class-level graph
    assert not any(e["data"]["source"] == e["data"]["target"] for e in g["edges"])


def test_every_site_has_member_endpoints():
    g = graph()
    ids = set()
    for n in g["nodes"]:
        d = n["data"]
        ids.add(d["id"])
        for m in d.get("methods", []):
            ids.add(m["id"])
        for f in d.get("fields", []):
            ids.add(f["id"])
    sites = [s for e in g["edges"] for s in e["data"]["sites"]] + g["intra"]
    assert sites and all(s["sid"] in ids and s["tid"] in ids for s in sites)
    # a creation targets the constructor when there is one
    e = {(x["data"]["kind"], x["data"]["source"], x["data"]["target"]): x["data"] for x in g["edges"]}
    sites = e[("instantiates", "c:model:WolfSheep", "c:agents:Grass")]["sites"]
    assert sites[0]["sid"] == "c:model:WolfSheep.__init__" and sites[0]["tid"] == "c:agents:Grass.__init__"


def test_associations_have_role_multiplicity_and_composition():
    g = graph()
    a = {(x["src"], x["role"]): x for x in g["assocs"]}
    sheep = a[("c:model:WolfSheep", "sheep")]
    assert (sheep["tgt"], sheep["mult"], sheep["comp"]) == ("c:agents:Sheep", "0..*", True)   # list[Sheep], built in __init__
    grass = a[("c:model:WolfSheep", "grass_patches")]                                           # no annotation: list comprehension
    assert (grass["tgt"], grass["mult"]) == ("c:agents:Grass", "0..*")
    assert a[("c:model:WolfSheep", "grid")]["tgt"] == "x:mesa.space.MultiGrid"


def test_multiplicity_from_annotations_and_abstract_classes(tmp_path):
    (tmp_path / "m.py").write_text(
        "from abc import ABC, abstractmethod\nfrom typing import Optional\n\n"
        "class Base(ABC):\n    @abstractmethod\n    def f(self): ...\n\n"
        "class Other:\n    pass\n\n"
        "class A(Base):\n"
        "    def __init__(self, shared: Other):\n"
        "        self.one = Other()\n"
        "        self.maybe: Optional[Other] = None\n"
        "        self.many: list[Other] = []\n"
        "        self.table: dict[str, Other] = {}\n"
        "        self.shared = shared\n"
        "    def f(self): ...\n")
    an = Analyzer(tmp_path); an.refresh(force=True)
    n = nodes(an.graph)
    assert n["c:m:Base"]["abstract"] is True and n["c:m:A"]["abstract"] is False
    a = {x["role"]: x for x in an.graph["assocs"]}
    assert (a["one"]["mult"], a["one"]["comp"]) == ("1", True)           # created in __init__
    assert (a["maybe"]["mult"], a["maybe"]["comp"]) == ("0..1", False)
    assert a["many"]["mult"] == "0..*" and a["table"]["mult"] == "0..*"
    assert (a["shared"]["mult"], a["shared"]["comp"]) == ("1", False)    # handed in, not created


def test_folder_named_env_is_scanned_but_real_virtualenvs_are_not(tmp_path):
    (tmp_path / "env").mkdir(); (tmp_path / "env" / "ward.py").write_text("class Ward:\n    pass\n")
    (tmp_path / ".venv").mkdir(); (tmp_path / ".venv" / "x.py").write_text("class Hidden:\n    pass\n")
    (tmp_path / "myenv").mkdir(); (tmp_path / "myenv" / "pyvenv.cfg").write_text("home = /usr/bin\n")
    (tmp_path / "myenv" / "y.py").write_text("class AlsoHidden:\n    pass\n")
    an = Analyzer(tmp_path); an.refresh(force=True)
    labels = {d["label"] for d in nodes(an.graph).values() if d["kind"] == "class"}
    assert labels == {"Ward"}
