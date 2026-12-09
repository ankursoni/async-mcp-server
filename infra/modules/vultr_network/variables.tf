variable "prefix" {
  description = "Prefix for resources"
  type        = string
}
variable "environment" {
  description = "Environment"
  type        = string
}
variable "regions" {
  description = "Vultr Region List"
  type        = list(string)
}
variable "subnets" {
  description = "Subnet List"
  type        = list(string)
}
variable "allow_ssh_ipv4s" {
  description = "IPv4 addresses to allow SSH access"
  type        = list(string)
}
