module "vultr_network" {
  source          = "./modules/vultr_network"
  providers       = { vultr = vultr }
  prefix          = var.prefix
  environment     = var.environment
  regions         = concat(var.regions, [var.witness_region])
  subnets         = ["frontend", "app", "compute", "data"]
  allow_ssh_ipv4s = var.allow_ssh_ipv4s
}

module "vultr_compute" {
  source            = "./modules/vultr_compute"
  providers         = { vultr = vultr }
  prefix            = var.prefix
  environment       = var.environment
  vpcs_by_regions   = module.vultr_network.vpcs_by_regions
  ssh_keys          = var.ssh_keys
  firewall_group_id = module.vultr_network.firewall_group_id
  witness_region    = var.witness_region
  # reserved_ips_by_regions = module.vultr_network.reserved_ips_by_regions
}
