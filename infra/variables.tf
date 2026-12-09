variable "vultr_api_key" {
  description = "Vultr API Key"
  type        = string
}
variable "prefix" {
  description = "Prefix for resources"
  type        = string
  default     = "async-mcp-server"
}
variable "environment" {
  description = "Environment"
  type        = string
  default     = "dev"
}
variable "regions" {
  description = "Vultr Region List"
  type        = list(string)
  default     = ["mel", "syd"]
}
variable "witness_region" {
  description = "Region for witness instances"
  type        = string
  default     = "sin"
}
variable "ssh_keys" {
  description = "SSH Keys"
  type = list(object({
    key_id    = string
    key_value = string
  }))
  default = []
}
variable "allow_ssh_ipv4s" {
  description = "IPv4 addresses to allow SSH access"
  type        = list(string)
  default     = []
}
