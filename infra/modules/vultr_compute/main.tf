locals {
  instance_plans = {
    "basic"   = "vhp-1c-1gb-amd" # shared cpu, 1 core, 1GB RAM, 25GB SSD, $6/mo
    "general" = "vhp-1c-2gb-amd" # shared cpu, 1 core, 2GB RAM, 50GB SSD, $12/mo
    "cpu"     = "vhp-2c-2gb-amd" # shared cpu, 2 core, 2GB RAM, 60GB SSD, $18/mo
    "memory"  = "vhp-2c-4gb-amd" # shared cpu, 2 core, 4GB RAM, 100GB SSD, $24/mo
  }
  instance_count_per_tier = {
    "basic"   = 1
    "general" = 0
    "cpu"     = 1
    "memory"  = 0
  }
  instance_os_id = {
    "basic"   = 2625 # Debian 13 x64 (trixie)
    "general" = 2625 # Debian 13 x64 (trixie)
    "cpu"     = 2625 # Debian 13 x64 (trixie)
    "memory"  = 2625 # Debian 13 x64 (trixie)
  }
  flattened_instances = flatten([
    for region, vpcs in var.vpcs_by_regions : [
      for vpc in vpcs : [
        for tier, count in local.instance_count_per_tier : [
          for i in range(count) : {
            region          = region
            subnet          = vpc.subnet
            id              = vpc.id
            v4_subnet       = vpc.v4_subnet
            tier            = tier
            instance_plan   = local.instance_plans[tier]
            instance_os_id  = local.instance_os_id[tier]
            instance_number = i + 1
          }
        ] if tier != "basic" || region == var.witness_region
      ] if vpc.subnet == "compute"
    ]
  ])
  flattened_load_balancers = flatten([
    for region, vpcs in var.vpcs_by_regions : [
      for vpc in vpcs : {
        region         = region
        id             = vpc.id
        instance_count = sum([for tier, count in local.instance_count_per_tier : count if tier != "basic"])
      } if vpc.subnet == "frontend"
    ]
  ])
}

resource "vultr_ssh_key" "ssh_key" {
  for_each = { for ssh_key in var.ssh_keys : ssh_key.key_id => ssh_key.key_value }
  name     = "${each.key}-ssh-key"
  ssh_key  = each.value
}

resource "vultr_instance" "instance" {
  for_each = {
    for instance in local.flattened_instances : "${instance.region}-${instance.tier}-${instance.instance_number}" => {
      region          = instance.region
      tier            = instance.tier
      id              = instance.id
      v4_subnet       = instance.v4_subnet
      instance_plan   = instance.instance_plan
      instance_os_id  = instance.instance_os_id
      instance_number = instance.instance_number
    }
  }
  region              = each.value.region
  label               = "${var.prefix}-${var.environment}-${each.value.region}-${each.value.tier}-instance-${each.value.instance_number}"
  plan                = each.value.instance_plan
  os_id               = each.value.instance_os_id
  firewall_group_id   = var.firewall_group_id
  vpc_ids             = [each.value.id]
  ssh_key_ids         = [for ssh_key in vultr_ssh_key.ssh_key : ssh_key.id]
  backups             = "enabled"
  enable_ipv6         = true
  disable_public_ipv4 = false
  hostname            = "${var.prefix}-${var.environment}-${each.value.region}-${each.value.tier}-instance-${each.value.instance_number}"
  tags = [
    "environment=${var.environment}", "region=${each.value.region}", "tier=${each.value.tier}",
    "v4_subnet=${each.value.v4_subnet}", "instance_plan=${each.value.instance_plan}"
  ]
  user_scheme = "limited"
  backups_schedule {
    type = "daily"
    hour = "23"
  }
}

resource "vultr_instance_ipv4" "instance_ipv4" {
  for_each    = vultr_instance.instance
  instance_id = each.value.id
  reboot      = false
}

resource "vultr_load_balancer" "load_balancer" {
  for_each = {
    for load_balancer in local.flattened_load_balancers : load_balancer.region => {
      region         = load_balancer.region
      id             = load_balancer.id
      instance_count = load_balancer.instance_count
    } if load_balancer.instance_count > 0
  }
  region = each.value.region
  label  = "${var.prefix}-${var.environment}-${each.value.region}-load-balancer"
  # The app (uvicorn) listens on 8000 and serves the MCP + REST surfaces there,
  # so the LB must forward to and health-check port 8000, not 80. Keep this in
  # sync with the app's `mcp_server_port` config (default 8000). The compute
  # firewall group must allow the LB -> backend on this port.
  forwarding_rules {
    frontend_protocol = "http"
    frontend_port     = 80
    backend_protocol  = "http"
    backend_port      = 8000
  }
  balancing_algorithm = "leastconn"
  attached_instances  = [for key, instance in vultr_instance.instance : instance.id if startswith(key, "${each.value.region}-")]

  health_check {
    protocol            = "http"
    port                = 8000
    check_interval      = 5
    response_timeout    = 5
    unhealthy_threshold = 5
    healthy_threshold   = 5
    path                = "/health"
  }

  vpc = each.value.id

  firewall_rules {
    port    = 80
    ip_type = "v4"
    source  = "cloudflare"
  }
}