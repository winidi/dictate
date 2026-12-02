# Demo Dictate server for store reviewers

A Dictate server without written text (no GPU), so a reviewer can try the
phone app without a PC. It runs next to the network server on the same host.

    ~/dictate-demo/            this folder, plus app/ (the server sources:
                               *.py, server/, windows-setup/testsatz.wav from
                               the dictate repository)
    docker compose up -d       listens on 127.0.0.1:18100
    docker compose exec server python -m server token add google-review

Caddy, inside the block of the network server:

    handle_path /demo/* {
        reverse_proxy 127.0.0.1:18100
    }

The setup code for the reviewer is
`dictate://setup?server=https%3A%2F%2F<host>%2Fdemo&token=<token>&name=Demo`.
Tokens are not kept in this repository.
