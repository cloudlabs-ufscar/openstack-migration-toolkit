OpenStack Migration Toolkit Style Commandments
==============================================

Read the OpenStack Style Commandments:
https://docs.openstack.org/hacking/latest/user/hacking.html

Project-Specific Guidelines
---------------------------

- Maximum line length is 79 characters (enforced by ``flake8`` / ``hacking``).
- Configuration options and CLI flags are registered through ``oslo.config``.
- Logging uses ``oslo.log`` with ``%``-style message formatting and writes to
  ``stderr`` so ``stdout`` carries clean CLI tables, graphs, or JSON artifacts.
- Cloud API interactions go exclusively through ``openstacksdk`` proxies or
  REST adapters so tests can inject deterministic in-memory fakes without a
  live OpenStack control plane.
- Recon, grouping, graph construction, compatibility evaluation, and migration
  planning are pure or side-effect-isolated layers over immutable dataclasses.
