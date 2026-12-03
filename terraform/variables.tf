variable "aws_region" {
  description = "AWS region to deploy into."
  type        = string
  default     = "ap-south-1"
}

variable "instance_type" {
  description = "EC2 instance type (t3.micro is free-tier eligible in most regions)."
  type        = string
  default     = "t3.micro"
}

variable "ssh_public_key" {
  description = "Contents of your SSH public key (e.g. the output of `cat ~/.ssh/id_ed25519.pub`)."
  type        = string
}

variable "admin_cidr" {
  description = "CIDR allowed to SSH to the server, e.g. 203.0.113.7/32. Do not leave this open to the world."
  type        = string

  validation {
    condition     = can(cidrhost(var.admin_cidr, 0)) && var.admin_cidr != "0.0.0.0/0"
    error_message = "admin_cidr must be a valid CIDR and must not be 0.0.0.0/0."
  }
}

variable "root_volume_gb" {
  description = "Size of the root disk in GiB."
  type        = number
  default     = 20
}
