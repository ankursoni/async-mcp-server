output "vpcs_by_regions" {
  value = {
    for region, vpcs in {
      for idx, vpc in vultr_vpc.vpc : vpc.region => {
        idx            = idx
        id             = vpc.id
        subnet         = split("-", idx)[1]
        description    = vpc.description
        v4_subnet      = vpc.v4_subnet
        v4_subnet_mask = vpc.v4_subnet_mask
      }...
    } : region => vpcs
  }
}

output "firewall_group_id" {
  value = vultr_firewall_group.firewall_group.id
}

# output "reserved_ips_by_regions" {
#   value = {
#     for region, reserved_ips in {
#       for idx, reserved_ip in vultr_reserved_ip.reserved_ip : reserved_ip.region => {
#         idx     = idx
#         id      = reserved_ip.id
#         tier    = split("-", idx)[1]
#         ip_type = reserved_ip.ip_type
#         label   = reserved_ip.label
#       }...
#     } : region => reserved_ips
#   }
# }
