# The cost guardrail: e-mail to the billing account's admins as spend crosses each threshold. A budget alerts; it
# does not stop spend. The free trial itself never charges a card: when the credit runs out or 90 days pass,
# Google pauses the resources unless the owner has upgraded to a paid account.
resource "google_billing_budget" "desk" {
  count           = var.billing_account == "" ? 0 : 1
  billing_account = var.billing_account
  display_name    = "desk-gcp-trial"

  budget_filter {
    projects = ["projects/${data.google_project.this.number}"]
    # Count spend before credits, so the alert reflects what the desk would cost once the trial ends.
    credit_types_treatment = "EXCLUDE_ALL_CREDITS"
  }

  # No currency_code: the budget takes the billing account's own currency, and any other one is refused with a bare
  # 400 "invalid argument" (this account does not bill in USD).
  amount {
    specified_amount {
      units = tostring(var.monthly_budget)
    }
  }

  dynamic "threshold_rules" {
    for_each = [0.25, 0.5, 0.9, 1.0]
    content {
      threshold_percent = threshold_rules.value
    }
  }
  threshold_rules {
    threshold_percent = 1.0
    spend_basis       = "FORECASTED_SPEND"
  }

  depends_on = [google_project_service.apis]
}
