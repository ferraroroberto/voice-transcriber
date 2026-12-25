"""The tray-started webapp keeps its output, so a crash leaves a traceback."""

from __future__ import annotations

import app.webapp.manager as manager_module
from app.webapp.manager import SERVER_LOG, WebappManager, WebappRuntimeConfig


def test_start_sends_the_server_output_to_its_own_log(mocker):
    mocker.patch.object(WebappManager, "is_reachable", return_value=False)
    mocker.patch.object(WebappManager, "is_port_in_use", return_value=False)
    spawn = mocker.patch.object(manager_module, "spawn_managed")

    WebappManager(WebappRuntimeConfig(port=18443)).start(wait=False)

    assert spawn.call_args.kwargs["log_path"] == SERVER_LOG
    assert SERVER_LOG.name == "server.log"
