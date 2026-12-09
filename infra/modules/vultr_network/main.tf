locals {
  v4_subnets = {
    "frontend" = {
      dev = "10.0.0.0",
      staging = "10.9.0.0",
      prod = "10.10.0.0"
    },
    "app" = {
      dev = "10.0.64.0",
      staging = "10.9.64.0",
      prod = "10.10.64.0"
    },
    "compute" = {
      dev = "10.0.128.0",
      staging = "10.9.128.0",
      prod = "10.10.128.0"
    },
    "data" = {
      dev = "10.0.192.0",
      staging = "10.9.192.0",
      prod = "10.10.192.0"
    }
  }
  v4_subnet_masks = {
    "frontend" = 18 # 16,384 IPs
    "app" = 18      # 16,384 IPs
    "compute" = 18  # 16,384 IPs
    "data" = 18     # 16,384 IPs
  }
  vpc_config = flatten([
    for region in var.regions : [
      for subnet in var.subnets : {
        region         = region
        subnet         = subnet
        v4_subnet      = local.v4_subnets[subnet][var.environment]
        v4_subnet_mask = local.v4_subnet_masks[subnet]
      }
    ]
  ])
}

resource "vultr_vpc" "vpc" {
  for_each       = { for entry in local.vpc_config : "${entry.region}-${entry.subnet}" => entry }
  region         = each.value.region
  description    = "${var.prefix}-${var.environment}-${each.value.region}-${each.value.subnet}-vpc"
  v4_subnet      = each.value.v4_subnet
  v4_subnet_mask = each.value.v4_subnet_mask
}

resource "vultr_firewall_group" "firewall_group" {
  description = "firewall-group"
}

resource "vultr_firewall_rule" "firewallrule" {
  for_each          = toset(var.allow_ssh_ipv4s)
  firewall_group_id = vultr_firewall_group.firewall_group.id
  protocol          = "tcp"
  ip_type           = "v4"
  subnet            = each.value
  subnet_size       = 32
  port              = "22"
}

# resource "vultr_reserved_ip" "reserved_ip" {
#   for_each = { for entry in local.vpc2_config : "${entry.region}-${entry.subnet}" => entry }
#   region   = each.value.region
#   label    = "${var.prefix}-${var.environment}-${each.value.region}-reserved-ip"
#   ip_type  = local.ip_type
# }
