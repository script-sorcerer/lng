import argparse
import importlib
import sys

CORE = ("gate", "graph", "adapter", "advice")
OPTIONAL = ("integrity", "services", "setup", "runner_manual", "runner_ssh", "runner_ci", "mutation", "practice")


def parser():
    p = argparse.ArgumentParser(prog="lng", description="loops and graphs: deterministic gate and unit graph")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in CORE + OPTIONAL:
        try:
            mod = importlib.import_module(f".{name}", __package__)
        except ModuleNotFoundError as e:
            if name in CORE or e.name != f"{__package__}.{name}":
                raise
            continue
        if hasattr(mod, "register"):
            mod.register(sub)
    return p


def main(argv=None):
    a = parser().parse_args(argv)
    return a.func(a)


if __name__ == "__main__":
    sys.exit(main())
