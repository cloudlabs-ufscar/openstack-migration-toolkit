terraform {
  required_version = ">= 1.8"
  required_providers {
    mgc = {
      source  = "magalucloud/mgc"
      version = ">= 0.46.1"
    }
    local = {
      source = "hashicorp/local"
    }
  }
}

provider "mgc" {
  api_key = var.mgc_api_key
  region  = var.mgc_region
}
