output "public_ip" {
  description = "Public IP of the server."
  value       = aws_eip.app.public_ip
}

output "ansible_inventory" {
  description = "Paste into ansible/inventory.ini."
  value       = "[app]\nmrask-server ansible_host=${aws_eip.app.public_ip} ansible_user=ubuntu ansible_ssh_private_key_file=~/.ssh/id_ed25519"
}
