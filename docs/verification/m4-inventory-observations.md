# Observe inventory from a simulated BrickLink store

Open **BrickLink inventory** in the signed-in Workbench. Each attempt reads two scopes from the fictional store, available inventory and stockroom A. The most recent complete sweep supplies the quantities for both scopes. Select a later incomplete attempt to see what it actually observed. An unread or failed scope has an unknown quantity. Earlier observations retain their timestamps and the seller’s description for each lot.

The fixture has two used copies of the same train. Lot 41001 includes its original box and printed manual and is available for sale. Lot 41002 has neither accessory and is in stockroom A. Both use catalog number `LAB-TRAIN`. They have separate store inventory IDs. The description records what the seller wrote. BrickVault’s structured box and manual fields come from its own inspection workflow. [BrickLink inventory resource and list method](https://static.bricklink.com/alpha/default/api_wiki.html)

## Run a sweep

On the machine running the isolated V2 instance, start the simulator from the repository root.

```sh
python scripts/foundation/inventory_simulator.py --port 49700
```

In another shell on the same machine, set `instance_dir` to the running V2 instance directory. Generate a UUID once per new sweep and keep it with its confirmation. For example, on Linux:

```sh
sweep_id=$(python -c 'import uuid; print(uuid.uuid4())')
python scripts/foundation/manage.py observe-inventory --state "$instance_dir" --simulator-port 49700 --sweep-id "$sweep_id"
```

On Windows, use `$sweep_id = [guid]::NewGuid()` and pass `--state $instance_dir` with the path to the isolated instance. Refresh **BrickLink inventory** to read the result. If confirmation is lost, rerun the command with the same ID. A new ID records a new attempt. The collector uses a fixed loopback address and sends only inventory GET requests. Observations are stored separately from physical stock, reservations, offer backing and prices.

## Check incomplete coverage

The starting quantities are three available and two in stockroom A. Stop the simulator, restart it on the same port with `--available-quantity 1 --stockroom-unavailable`, and run a sweep with a new ID. The available read shows one. The stockroom request fails, so the latest complete quantities still show three and two. Restart the simulator with `--available-quantity 1` and repeat with another new ID. The new complete sweep now shows one and two. Both earlier attempts are available in history.

The automated scenario changes the fixture within one running simulator, restarts Workbench, repeats saved sweep IDs and checks the original local offers. It also stops the collector between scope responses and checks that the saved available lots survive. Replaying that interrupted sweep records the missing scope as interrupted without issuing another store request. Live store identity, additional inventory scopes and publication have separate qualification steps. [Observation workflow](https://github.com/abrianbaker80/BrickVault-V2/issues/63) · [Live lot comparison](https://github.com/abrianbaker80/BrickVault-V2/issues/56)
