"""The target stack keeps a fixed address per service (no Docker, no network).

WHY: nginx resolves "api" once at startup. Without fixed addresses, a restart of api while db was
stopped could take db's freed address, db then came back on api's old one, and nginx proxied to
db (502) until the proxy restarted, even after the right fix (2026-12-04, reproduced on Om's
WSL2: evals/repro/db-after-api-restart.sh). These tests pin the fix in target/docker-compose.yml.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path

import yaml

COMPOSE = Path(__file__).resolve().parents[1] / "target" / "docker-compose.yml"


def _compose() -> dict:
    return yaml.safe_load(COMPOSE.read_text())


def test_every_service_has_its_own_fixed_address_inside_the_subnet():
    compose = _compose()
    (pool,) = compose["networks"]["target"]["ipam"]["config"]
    subnet = ipaddress.ip_network(pool["subnet"])
    dynamic = ipaddress.ip_network(pool["ip_range"])

    addresses = {}
    for name, service in compose["services"].items():
        address = ipaddress.ip_address(service["networks"]["target"]["ipv4_address"])
        assert address in subnet, name
        # Docker hands out ip_range to anything else that joins: a fixed address there could
        # be taken by another container first.
        assert address not in dynamic, name
        addresses[name] = address
    assert len(set(addresses.values())) == len(addresses)  # no two services share one
    assert set(addresses) == {"proxy", "api", "db", "cache"}


def test_the_subnet_avoids_dockers_default_pools_and_the_gcp_subnet():
    (pool,) = _compose()["networks"]["target"]["ipam"]["config"]
    subnet = ipaddress.ip_network(pool["subnet"])
    for taken in ("172.16.0.0/12", "192.168.0.0/16", "10.10.0.0/24"):  # Docker defaults; ir-subnet
        assert not subnet.overlaps(ipaddress.ip_network(taken)), taken
