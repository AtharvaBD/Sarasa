"""Checks config.json loads and paths resolve."""
from helper import Checker, ROOT

c = Checker("config")

def t_import():
    global config
    from poller import config

def t_root():
    assert config.ROOT == ROOT, f"{config.ROOT} != {ROOT}"

def t_sections():
    needed = ["paths", "gmail", "poller", "model", "classifier", "extractor", "resolver", "db"]
    missing = [k for k in needed if k not in config.cfg]
    assert not missing, f"missing sections: {missing}"

def t_paths():
    for name in config.cfg["paths"]:
        p = config.path(name)
        assert p.startswith(str(ROOT)), f"{name} resolves outside project: {p}"

def t_database_path():
    assert config.path("database").endswith("data/jobs.db"), config.path("database")

def t_private_paths():
    for name in ("credentials", "token"):
        assert config.cfg["paths"][name].startswith("systemdata/"), f"{name} should live in systemdata/"
    for name in ("database", "state", "classifier_log"):
        assert config.cfg["paths"][name].startswith("data/"), f"{name} should live in data/"

for name, fn in [("poller.config imports", t_import), ("ROOT is the project folder", t_root),
                 ("all config sections exist", t_sections), ("paths resolve inside project", t_paths),
                 ("database path is data/jobs.db", t_database_path),
                 ("private files go in systemdata/ or data/", t_private_paths)]:
    c.run(name, fn)
c.finish()