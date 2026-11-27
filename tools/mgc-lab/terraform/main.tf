locals {
  driver_name   = "${var.prefix}-driver"
  private_cidrs = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]
}

resource "mgc_network_security_groups" "lab" {
  name        = "${var.prefix}-sg"
  description = "OpenStack Migration Toolkit lab (${var.prefix})"
}

resource "mgc_network_security_groups_rules" "ssh" {
  description       = "SSH from allowed_cidr"
  direction         = "ingress"
  ethertype         = "IPv4"
  protocol          = "tcp"
  port_range_min    = 22
  port_range_max    = 22
  remote_ip_prefix  = var.allowed_cidr
  security_group_id = mgc_network_security_groups.lab.id
}

resource "mgc_network_security_groups_rules" "internal" {
  for_each          = toset(local.private_cidrs)
  description       = "All traffic from private range ${each.value}"
  direction         = "ingress"
  ethertype         = "IPv4"
  remote_ip_prefix  = each.value
  security_group_id = mgc_network_security_groups.lab.id
}

resource "mgc_virtual_machine_instances" "driver" {
  name                     = local.driver_name
  machine_type             = var.driver_machine_type
  image                    = "cloud-ubuntu-24.04 LTS"
  ssh_key_name             = var.ssh_key_name
  creation_security_groups = [mgc_network_security_groups.lab.id]

  user_data = base64encode(<<-EOT
    #cloud-config
    hostname: ${local.driver_name}
    preserve_hostname: false
  EOT
  )
}

resource "mgc_network_public_ips" "driver" {
  description = "Public IPv4 for ${local.driver_name}"
  vpc_id      = mgc_virtual_machine_instances.driver.vpc_id
}

resource "mgc_network_public_ips_attach" "driver" {
  public_ip_id = mgc_network_public_ips.driver.id
  interface_id = mgc_virtual_machine_instances.driver.network_interface_id
}

resource "mgc_virtual_machine_instances" "hosts" {
  for_each                 = var.hosts
  name                     = "${var.prefix}-${each.key}"
  machine_type             = each.value.machine_type
  image                    = each.value.image
  ssh_key_name             = var.ssh_key_name
  creation_security_groups = [mgc_network_security_groups.lab.id]

  user_data = base64encode(<<-EOT
    #cloud-config
    hostname: ${var.prefix}-${each.key}
    preserve_hostname: false
  EOT
  )
}

resource "local_file" "ssh_config" {
  filename        = "${path.module}/../ssh_config"
  file_permission = "0600"
  content = join("\n", concat([
    "Host *",
    "  User ubuntu",
    "  IdentityFile ${pathexpand(var.ssh_private_key_path)}",
    "  IdentitiesOnly yes",
    "  StrictHostKeyChecking no",
    "  UserKnownHostsFile /dev/null",
    "  LogLevel ERROR",
    "  ServerAliveInterval 30",
    "  ControlMaster auto",
    "  ControlPath ~/.ssh/omt-%C",
    "  ControlPersist 10m",
    "",
    "Host driver",
    "  HostName ${mgc_network_public_ips.driver.public_ip}",
    ""
    ], flatten([
      for name, vm in mgc_virtual_machine_instances.hosts : [
        "Host ${name}",
        "  HostName ${vm.local_ipv4}",
        "  ProxyJump driver",
        ""
      ]
  ])))
  depends_on = [mgc_network_public_ips_attach.driver]
}
