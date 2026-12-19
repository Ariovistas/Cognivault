# Web Security Basics

## Storing passwords

Passwords should never be stored in plain text. A password hashing function such as scrypt, bcrypt or Argon2 turns a password into a hash that is slow to compute on purpose. A salt is a random value stored with each hash so that two users with the same password get different hashes and precomputed rainbow tables do not work.

## TLS

TLS (Transport Layer Security) encrypts traffic between a browser and a server. During the TLS handshake the server presents a certificate signed by a certificate authority, and the two sides agree on session keys. HTTPS is simply HTTP carried over TLS.

## Cross-site scripting

Cross-site scripting (XSS) happens when an attacker gets a web page to run their JavaScript in another user's browser, for example through an unescaped comment. Escaping output, using a Content Security Policy and avoiding inline scripts all reduce the risk of XSS.

## Cross-site request forgery

Cross-site request forgery (CSRF) tricks a logged-in user's browser into sending an unwanted request to a site that trusts it. SameSite cookies and a CSRF token that the page must send back with every state-changing request protect against CSRF.

## SQL injection

SQL injection happens when user input is pasted into a SQL query, so the input can change the query itself. Parameterised queries, where the input is passed separately from the SQL text, prevent SQL injection.

## Least privilege

The principle of least privilege says every user and program should get only the access it needs for its job. Role-based access control (RBAC) applies the principle by giving permissions to roles, such as viewer, editor and owner, and assigning people to roles.
