def before_checks(ctx):
    return None


def after_checks(ctx, results):
    return None


def decide(ctx, v):
    return "hold" if v.get("lane") == 3 else "green"


def validate_unit(unit, adapter):
    return []


def register(sub):
    pass


def approved(run_dir, unit_id, v):
    return False
