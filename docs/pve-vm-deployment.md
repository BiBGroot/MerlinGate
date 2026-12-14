# PVE VM release deployment

Use the VM image when you want a separate Debian kernel instead of a privileged LXC sharing the PVE host kernel. The release provides `merlingate-debian13-pve-vm-amd64-v0.4.0.qcow2`, a complete bootable Debian 13 disk with Cloud-Init and the gateway software preinstalled. It is built from the [official Debian genericcloud image](https://cloud.debian.org/images/cloud/trixie/latest/) with [virt-customize](https://libguestfs.org/virt-customize.1.html), not copied from the private reference VM.

The VM and LXC assets use identical application files from the same release and an AMD64 v1 Mihomo binary, so a default virtual CPU does not need AVX2/AMD64 v3 support. Both include all-line probe completion tracking and sortable monitoring tables. The VM release workflow checks application hashes and boots an isolated copy with QEMU before publishing. This smoke check proves boot and preinstalled software availability; it does not exercise your PVE bridge, router, proxy credentials, or WAN.

## Import the disk

Download the VM disk, matching Merlin archive and `SHA256SUMS` from [v0.4.0](https://github.com/BiBGroot/MerlinGate/releases/tag/v0.4.0). Verify the downloaded assets with `sha256sum --ignore-missing -c SHA256SUMS`. Choose an unused VM ID; **do not reuse the ID of an existing VM**. The following examples use 102, `local-lvm` and `vmbr0`; replace them for your PVE installation.

```sh
qm create 102 --name merlingate --ostype l26 \
  --cores 2 --memory 2048 --net0 virtio,bridge=vmbr0,firewall=0 \
  --scsihw virtio-scsi-single --serial0 socket --vga serial0 --agent enabled=1
qm importdisk 102 merlingate-debian13-pve-vm-amd64-v0.4.0.qcow2 local-lvm
qm config 102
```

The imported disk appears as `unused0`. Attach the **actual volume ID printed by `qm config`**, for example:

```sh
qm set 102 --scsi0 local-lvm:vm-102-disk-0,discard=on
qm set 102 --ide2 local-lvm:cloudinit --boot order=scsi0
qm set 102 --ciuser admin --sshkeys /root/.ssh/id_ed25519.pub \
  --ipconfig0 ip=192.168.50.2/24,gw=192.168.50.1 --nameserver 192.168.50.1
qm set 102 --onboot 1
qm start 102
```

Supply your own SSH public key. There is no shared root password, management password, controller secret, private key, subscription, or selected client in the published disk. Cloud-Init creates the login account and configures the static address. The virtual disk is 16 GB and Cloud-Init grows the filesystem on first boot. SeaBIOS and a single bridged VirtIO NIC are the documented import path. A NoCloud drive is required for first-boot access; do not boot the image and expect a default password.

The NIC must join the same LAN as Merlin, with an unused reserved static address. Do not attach the VM directly to WAN, enable IP forwarding on PVE for this deployment, or change clients' DHCP default gateway. Merlin remains their gateway. The guest manages its own nftables policy; unrelated applications belong in separate guests.

## Initialize the gateway

Wait for `cloud-init status --wait` inside the guest, then inspect `ip -br address` to find its interface name (often `ens18`, not `eth0`). Log in with the Cloud-Init account and your key:

```sh
ssh admin@192.168.50.2
sudo cloud-init status --wait
ip -br address
sudo env GATEWAY_IP=192.168.50.2 ROUTER_IP=192.168.50.1 \
  LAN_CIDR=192.168.50.0/24 LAN_INTERFACE=ens18 \
  WEB_AUTH_USER=admin WEB_AUTH_PASSWORD='choose-a-long-unique-password' \
  /usr/local/sbin/mihomo-gateway-setup
```

Setup downloads the routing lists, generates private configuration and a self-signed certificate, and starts gateway services. Before initialization, the image does not enable gateway packet-processing services or select router devices. Open `https://192.168.50.2:9091/`, verify the certificate, add your own server/subscription, save, and test a line. Install the **matching Merlin package** using [the router installation instructions](pve-lxc-deployment.md#3-install-the-paired-merlin-package). Select one non-critical client first.

For backups use ordinary PVE VM backups plus the gateway backup command. For an existing deployment, replacing its disk with this image is not an upgrade: preserve settings and counters and follow the repository update procedure. A fresh image intentionally contains no previous deployment data.
