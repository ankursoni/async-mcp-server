variable "prefix" {
  description = "Prefix for resources"
  type        = string
}
variable "environment" {
  description = "Environment"
  type        = string
}
variable "vpcs_by_regions" {
  description = "VPCs by Regions"
  type = map(list(object({
    id        = string
    subnet    = string
    v4_subnet = string
  })))
}
variable "firewall_group_id" {
  description = "Firewall Group ID"
  type        = string
}
variable "witness_region" {
  description = "Region for basic (witness) instances"
  type        = string
}
variable "ssh_keys" {
  description = "SSH Keys"
  type = list(object({
    key_id    = string
    key_value = string
  }))
}
# variable "reserved_ips_by_regions" {
#   description = "Reserved IPs by Regions"
#   type = map(list(object({
#     id = string
#   })))
# }
