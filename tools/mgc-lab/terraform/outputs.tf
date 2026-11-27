output "driver_public_ip" {
  value = mgc_network_public_ips.driver.public_ip
}

output "host_private_ips" {
  value = { for k, v in mgc_virtual_machine_instances.hosts : k => v.local_ipv4 }
}
