run "accepts_operator_host_cidr" {
  command = plan

  variables {
    cluster_endpoint_public_access_cidrs = ["203.0.113.10/32"]
  }
}

run "accepts_restricted_network_cidr" {
  command = plan

  variables {
    cluster_endpoint_public_access_cidrs = ["10.42.0.0/16"]
  }
}

run "accepts_multiple_restricted_ipv4_cidrs" {
  command = plan

  variables {
    cluster_endpoint_public_access_cidrs = ["203.0.113.10/32", "10.42.0.0/16"]
  }
}

run "rejects_ipv4_default_route" {
  command = plan

  variables {
    cluster_endpoint_public_access_cidrs = ["0.0.0.0/0"]
  }

  expect_failures = [var.cluster_endpoint_public_access_cidrs]
}

run "rejects_ipv6_cidr" {
  command = plan

  variables {
    cluster_endpoint_public_access_cidrs = ["2001:db8::/32"]
  }

  expect_failures = [var.cluster_endpoint_public_access_cidrs]
}

run "rejects_invalid_cidr" {
  command = plan

  variables {
    cluster_endpoint_public_access_cidrs = ["not-a-cidr"]
  }

  expect_failures = [var.cluster_endpoint_public_access_cidrs]
}

run "rejects_empty_list" {
  command = plan

  variables {
    cluster_endpoint_public_access_cidrs = []
  }

  expect_failures = [var.cluster_endpoint_public_access_cidrs]
}

run "rejects_invalid_entry_in_nonempty_list" {
  command = plan

  variables {
    cluster_endpoint_public_access_cidrs = ["203.0.113.10/32", "::/0"]
  }

  expect_failures = [var.cluster_endpoint_public_access_cidrs]
}
