# Computer Networks: Study Notes


## The OSI model

The OSI model is a seven-layer reference model that describes how data moves between two devices on a network. From bottom to top the layers are physical, data link, network, transport, session, presentation and application. Each layer offers services to the layer above it and relies on the layer below it.

The physical layer carries raw bits as electrical, optical or radio signals. The data link layer groups bits into frames and uses MAC addresses to deliver frames between devices on the same link. Switches work mainly at the data link layer.

## Routing and the network layer

The network layer moves packets between different networks using logical addresses such as IP addresses. A router reads the destination IP address of each packet and looks it up in its routing table. The routing table lists known networks together with the next hop and an interface for each one, and the router forwards the packet along the entry with the longest matching prefix.

Routing tables can be filled by hand, which is called static routing, or learned automatically through routing protocols such as OSPF and BGP. OSPF picks paths by link cost inside one organisation, while BGP exchanges reachability between separate autonomous systems on the internet.

## TCP and UDP

The transport layer provides communication between processes using port numbers. TCP is a connection-oriented protocol that guarantees ordered, reliable delivery through sequence numbers, acknowledgements and retransmission. A TCP connection starts with a three-way handshake of SYN, SYN-ACK and ACK.

UDP is a connectionless protocol that sends independent datagrams without delivery guarantees. It has lower overhead than TCP, so it suits live audio, video calls, online games and DNS lookups, where speed matters more than perfect delivery.

## IP addressing

An IPv4 address is a 32-bit number usually written as four decimal octets, such as 192.168.1.10. A subnet mask splits the address into a network part and a host part. In CIDR notation, 192.168.1.0/24 means the first 24 bits identify the network, which leaves 254 usable host addresses.

IPv6 uses 128-bit addresses written in hexadecimal groups, which removes the address shortage that IPv4 faces.
