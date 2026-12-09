output "vpcs_by_regions" {
  value = module.vultr_network.vpcs_by_regions
}

output "firewall_group_id" {
  value = module.vultr_network.firewall_group_id
}

# output "reserved_ips_by_regions" {
#   value = module.vultr_network.reserved_ips_by_regions
# }

output "instances_by_regions" {
  value = module.vultr_compute.instances_by_regions
}

output "load_balancers_by_regions" {
  value = module.vultr_compute.load_balancers_by_regions
}
