terraform {
  required_version = ">= 1.14"
  required_providers {
    vultr = {
      source  = "vultr/vultr"
      version = "~> 2.30"
    }
  }
  backend "local" {
    path = "terraform.tfstate"
  }
}

provider "vultr" {
  api_key = var.vultr_api_key
}
