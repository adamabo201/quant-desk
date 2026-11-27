# The `default` VPC (#2233, docs/reference/infrastructure-inventory.md section 1). Google made it with four open
# firewall rules; they were imported (#2250) and then deleted (#2500): `default-allow-ssh` (tcp:22 from anywhere),
# `default-allow-rdp`, `default-allow-icmp` and `default-allow-internal` (every port between any two VMs, so a CI
# runner reached production). Ingress now is only the tagged rules in ../prod_vm.tf: 80/443 from Cloudflare and 22
# from IAP. Nothing needs VM-to-VM traffic: no load balancer or health
# check, no VPC connector, and the metadata server is always reachable.
# The VMs and firewalls in other roots name the network `default` as a literal.

resource "google_compute_network" "default" {
  name                    = "default"
  description             = "Default network for the project"
  auto_create_subnetworks = true
  routing_mode            = "REGIONAL"
  depends_on              = [google_project_service.apis]
}
