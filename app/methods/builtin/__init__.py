"""Built-in Method provider (provider_id='core', provider_version='1.0.0')."""
from __future__ import annotations

from app.methods.base import BaseMethod
from app.methods.builtin.core_methods import build_core_methods
from app.methods.builtin.http_request import HttpRequestMethod
from app.methods.builtin.misc import (
    DbExecuteMethod,
    DbQueryMethod,
    DelayMethod,
    FieldMapping, JsonTransformMethod,
    LogMethod,
)
from app.methods.builtin.waits import DelayMethodV11, WaitForSignalMethod
from app.storage.business import BusinessDataAccess

BUILTIN_PROVIDER_ID = "core"
BUILTIN_PROVIDER_VERSION = "1.0.0"


def build_builtin_methods(business: BusinessDataAccess, http_timeout: float = 30.0,
                          settings: object = None) -> list[BaseMethod]:
    methods = [
        HttpRequestMethod(default_timeout=http_timeout),
        LogMethod(),
        DelayMethod(),
        DelayMethodV11(settings),
        WaitForSignalMethod(settings),
        JsonTransformMethod(), FieldMapping(),
        DbQueryMethod(business, settings),
        DbExecuteMethod(business),
    ]
    if settings is not None:
        from .files import FileAction
        from .outbound import Outbound
        methods.extend(FileAction(settings,op) for op in ("info","exists","list","move","copy","delete"))
        methods.append(Outbound(settings,http_timeout))
        methods.extend(build_core_methods(settings))
    return methods
