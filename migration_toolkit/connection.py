# Licensed under the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License. You may obtain
# a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
# License for the specific language governing permissions and limitations
# under the License.

"""Factory functions for source and target openstacksdk connections."""

from __future__ import annotations

import os
from typing import Any

import openstack
from oslo_log import log as logging

LOG = logging.getLogger(__name__)

_ENV_AUTH_KEYS = (
    ('auth_url', 'AUTH_URL'),
    ('username', 'USERNAME'),
    ('password', 'PASSWORD'),
    ('project_name', 'PROJECT_NAME'),
    ('project_id', 'PROJECT_ID'),
    ('user_domain_name', 'USER_DOMAIN_NAME'),
    ('user_domain_id', 'USER_DOMAIN_ID'),
    ('project_domain_name', 'PROJECT_DOMAIN_NAME'),
    ('project_domain_id', 'PROJECT_DOMAIN_ID'),
    ('token', 'TOKEN'),
)


def _connect_from_prefixed_env(
    prefix: str,
    environ: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Build ``openstack.connect`` kwargs from ``<PREFIX>OS_*`` env vars."""
    env = environ if environ is not None else os.environ
    cloud_var = env.get('%sOS_CLOUD' % prefix)
    if cloud_var:
        return {'cloud': cloud_var}

    auth: dict[str, str] = {}
    for sdk_key, suffix in _ENV_AUTH_KEYS:
        val = env.get('%sOS_%s' % (prefix, suffix))
        if val:
            auth[sdk_key] = val
    if not auth.get('auth_url'):
        return None

    kwargs: dict[str, Any] = {'auth': auth}
    if auth.get('token') and not auth.get('username'):
        kwargs['auth_type'] = 'token'
    region = env.get('%sOS_REGION_NAME' % prefix)
    if region:
        kwargs['region_name'] = region
    interface = env.get('%sOS_INTERFACE' % prefix)
    if interface:
        kwargs['interface'] = interface
    insecure = env.get('%sOS_INSECURE' % prefix, '').lower()
    if insecure in ('1', 'true', 'yes'):
        kwargs['verify'] = False
    cacert = env.get('%sOS_CACERT' % prefix)
    if cacert and kwargs.get('verify') is not False:
        kwargs['verify'] = cacert
    return kwargs


def create_source_connection(conf, environ: dict[str, str] | None = None):
    """Create an admin connection to the source OpenStack cluster."""
    cloud_name = conf.source_cloud or conf.os_cloud
    if cloud_name:
        LOG.debug('Connecting to source cloud %r', cloud_name)
        return openstack.connect(cloud=cloud_name)

    prefixed = _connect_from_prefixed_env('SOURCE_', environ=environ)
    if prefixed is not None:
        LOG.debug('Connecting to source cloud via SOURCE_OS_* environment')
        return openstack.connect(**prefixed)

    LOG.debug('Connecting to source cloud via standard OS_* environment')
    return openstack.connect()


def create_target_connection(conf, environ: dict[str, str] | None = None):
    """Create an admin connection to the target OpenStack cluster."""
    if conf.target_cloud:
        LOG.debug('Connecting to target cloud %r', conf.target_cloud)
        return openstack.connect(cloud=conf.target_cloud)

    prefixed = _connect_from_prefixed_env('TARGET_', environ=environ)
    if prefixed is not None:
        LOG.debug('Connecting to target cloud via TARGET_OS_* environment')
        return openstack.connect(**prefixed)

    raise ValueError(
        'Target cloud is required: pass --target-cloud <name> or set '
        'TARGET_OS_* environment variables.')


def connect_as_project(conn, project_name: str):
    """Return a connection scoped to ``project_name`` on the same cloud."""
    if hasattr(conn, 'connect_as_project'):
        return conn.connect_as_project(project_name)
    return conn
