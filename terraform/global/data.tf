# The project's number: the budget's filter, Cloud Build's default Compute account and the Monitoring notification
# agent are named by it.
data "google_project" "this" {
  project_id = var.project_id
}
