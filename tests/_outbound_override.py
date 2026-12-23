"""Test-only: a copy of a configuration in which the consumer lines may be texted.

Production never allows this (sellbird.config refuses outbound contact to
individual lines, and campaigns.require_outbound refuses SMS campaigns to them).
The copy exists so the campaign mechanics (approval binding, send gate, STOP
handling) can be tested on temporary databases. Never use it for real data.
"""


def outbound_override(config):
    cfg = config.model_copy(deep=True)
    for bl in cfg.business_lines:
        if bl.key in cfg.icp.lines:
            bl.customer = "business"
            bl.direction = "outbound_allowed"
            bl.outbound_allowed = True
    return cfg
