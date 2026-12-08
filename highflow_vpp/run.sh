#!/usr/bin/with-contenv bashio
# shellcheck shell=bash
set -e

bashio::log.info "Starting HighFlow VPP bridge (read-only)"
cd /opt/highflow_vpp
exec python3 -m highflow_vpp
