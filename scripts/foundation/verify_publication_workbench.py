"""Follow a Workbench listing intent through the supervised fictional store."""

import subprocess
import sys
from threading import Thread

from instance import NO_WINDOW
from publication_simulator import PublicationStore, server_for
from verify_focused import isolated_instance
from verify_market_observations import MANAGE


def qualify_publication_workbench(lab, port, run_tests):
    store = PublicationStore()
    with server_for(store, 0) as server, isolated_instance(lab, "publication-workbench", port) as instance:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            subprocess.run([sys.executable, str(MANAGE), "configure-publication", "--state", str(instance.path),
                            "--simulator-port", str(server.server_port)], check=True, creationflags=NO_WINDOW)
            run_tests(instance, "publication")
            with store.lock:
                assert [request[0] for request in store.requests if request[0] != "GET"] == ["POST"]
                lot, = store.lots.values()
                assert lot["quantity"] == 1 and lot["description"] == "Original box and printed instructions included"
        finally:
            server.shutdown()
            thread.join()
