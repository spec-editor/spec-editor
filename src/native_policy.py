"""Inert Source-owned proof metadata; no journal imports."""


def source_policy(function, baseline, ported):
    """Record the reviewed read-seam change; return the original callable.

    Native facades still verify the actual function hash and declared signature.
    A captured function body is never installed over a Source-owned policy.
    """
    proof = {"baseline": baseline, "ported": ported}
    result = function
    function = getattr(function, "__func__", function)
    while True:
        function.__native_source_reads__ = proof
        if not hasattr(function, "__wrapped__"):
            break
        function = function.__wrapped__
    return result
