"""Optional native ports; policy recipes stay in their Source consumers."""


def _port():
    try:
        from spec_editor_core_bridge import primitives
    except ModuleNotFoundError as error:
        if error.name != "spec_editor_core_bridge":
            raise
        return None
    return primitives if primitives.available() else None


def small_answer(project_path, kinds, **recipe):
    port = _port()
    return port.small_answer(project_path, kinds, **recipe) if port else None


def project(project_path, recipe, state, query):
    port = _port()
    return (
        port.project(project_path, recipe, state, query)
        if port and recipe is not None
        else None
    )


def recipe_for(build, expected_fold):
    """A Source recipe follows its own current reference fold, or stays Python."""
    from functools import wraps

    @wraps(build)
    def checked(projection, *args, **kwargs):
        port = _port()
        if port is None:
            return None
        return port.guarded_recipe(
            projection, lambda: build(projection, *args, **kwargs), expected_fold
        )

    return checked
