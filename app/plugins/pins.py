"""Exact provider identities shared by management and lifecycle guards."""
from app.dependencies import active_provider_runs


def active_plugin_runs(conn, plugin_id, version):
    return active_provider_runs(conn, "plugin", plugin_id, version)
