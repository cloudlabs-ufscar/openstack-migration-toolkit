variable "mgc_api_key" {
  type      = string
  sensitive = true
}

variable "mgc_region" {
  type    = string
  default = "br-se1"
}

variable "ssh_key_name" {
  type        = string
  description = "Name of an SSH key registered in MGC"
}

variable "ssh_private_key_path" {
  type        = string
  description = "Local private key matching ssh_key_name"
}

variable "prefix" {
  type        = string
  default     = "lucas-omt"
  description = "Prefix for all MGC testbed resources"
}

variable "allowed_cidr" {
  type        = string
  description = "CIDR allowed to SSH into the driver VM"
}

variable "driver_machine_type" {
  type    = string
  default = "BV2-4-40"
}

variable "hosts" {
  type = map(object({
    image        = string
    machine_type = string
  }))
  default = {
    "j-yoga"         = { image = "cloud-ubuntu-22.04 LTS", machine_type = "BV4-16-100" }
    "n-gazpacho"     = { image = "cloud-ubuntu-24.04 LTS", machine_type = "BV4-16-100" }
    "n-gazpacho-ovn" = { image = "cloud-ubuntu-24.04 LTS", machine_type = "BV4-16-100" }
  }
}
