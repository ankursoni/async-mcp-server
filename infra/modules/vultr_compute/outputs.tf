output "instances_by_regions" {
  value = {
    for region, instances in {
      for idx, instance in vultr_instance.instance : instance.region => {
        idx         = idx
        id          = instance.id
        label       = instance.label
        main_ip     = instance.main_ip
        v6_main_ip  = instance.v6_main_ip
        hostname    = instance.hostname
        os_id       = instance.os_id
        tags        = instance.tags
        user_scheme = instance.user_scheme
        # default_password = instance.default_password
      }...
    } : region => instances
  }
}

output "load_balancers_by_regions" {
  value = {
    for region, load_balancers in {
      for idx, load_balancer in vultr_load_balancer.load_balancer : load_balancer.region => {
        idx                 = idx
        id                  = load_balancer.id
        label               = load_balancer.label
        balancing_algorithm = load_balancer.balancing_algorithm
        forwarding_rules    = load_balancer.forwarding_rules
        attached_instances  = load_balancer.attached_instances
        health_check        = load_balancer.health_check
        ipv4                = load_balancer.ipv4
        ipv6                = load_balancer.ipv6
        vpc                 = load_balancer.vpc
      }...
    } : region => load_balancers
  }
}
