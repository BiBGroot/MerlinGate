# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

LAN administrators monitoring and configuring the MerlinGate.

## Product Purpose

Select per-device routing, manage manual servers, subscriptions and rule providers, and inspect gateway health, connection traffic and recorded incidents.

## Capabilities and Constraints

The existing static HTML/JavaScript client uses authenticated Flask APIs. Chinese and English are supported. Traffic snapshots exclude Chinese fast-path traffic and closed core connections. UI work must not alter data-plane configuration or restart networking services. The current request replaces the Apple-inspired visual treatment with a style appropriate to monitoring and configuration.

## Product Principles

- Keep configuration actions distinct from observation.
- Preserve measurement scope and show failures without inventing healthy state.
- Preserve existing API contracts and unsaved fields across navigation.
- Keep the deployment lightweight and operational without third-party fonts.
