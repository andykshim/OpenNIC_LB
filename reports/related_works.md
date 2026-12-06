A Comprehensive Survey on SmartNICs: Architectures, Development Models, Applications, and Research Direction
https://arxiv.org/abs/2405.09499
End of “Moore’s Law” presents issues for software handling of packet
Traditional NIC > Offload NIC > Smart NIC
Offlaod NIC’s execute basic infrastructure functions to free CPU cycles
Checksum, encapsulation, TCP/IP
There’s no one SmartNIC architecture
NVIDIA Bluefield – CPU processor
AMD Pensando, flow engine for p4
AMD XIlinx, FPGA

Azure Accelerated Networking: SmartNICs in the Public Cloud	
https://www.microsoft.com/en-us/research/wp-content/uploads/2018/03/Azure_SmartNIC_NSDI_2018.pdf
Features/policies such as tunneling for virtual networks, security, load balancing are increasing CPU useage
This drives up cost, want to spare CPU for customers’ use
Azure SmartNIC uses FPGAs to handle policies
Has design goals such as to reduce CPU cycles, programmability, future implementation of features, HW heterogeneity, performance,scalability, serviceability etc.
Goal is to offload SDN policy they were doing in SW – called Virtual Filtering Platform – onto HW,
and also maintain compatibility with SR-IOV which shares PCIe devices amongst VM’s
Does evaluation of
Hardware options are evaluated:
ASIC – long development, baked in hardware can get outdated quick
SOC – latency in packet in and out of core is a problem, bearish about future scalibiility for 100 G +
FPGA is right choice
There’s some novel ideas of combining ASIC + embedded cores, but authors argue this doesn’t solve the underlying problem (when ASIC hands off a thing it can’t handle onto SW)
Architecture is built for VFP programming
Flow lookup -> flow action
They meet every goal they outline,
Note that HW development is more complex than SW, but 
Landscape is changing (for the better), becoming easier, more IP, etc
A hw sw codesign from the beginning as one team is key
And experienced hw engineers can do it well
Noting that this makes sense to microsoft due to hyperscale


SoftNIC: A Software NIC to Augment Hardware
https://www2.eecs.berkeley.edu/Pubs/TechRpts/2015/Archive/EECS-2015-155.pdf
Smart NIC is not free lunch
Complex, lack of flexibility can be issue
Proposes hybrid hardware software NIC, a software augmentation layer for NICs

Enabling Programmable Transport Protocols in High-Speed NICs
https://www.usenix.org/system/files/nsdi20-paper-arashloo.pdf
https://github.com/minmit/tonic
Transport protocols traditionally run of SW, industry is trying to put this in hardware:
RoCE/ RDMA
TCP
BUT: modifyable only by vendors, and only represent a handful of transport layer protocols
Need to have programmable hardware based transport protocols
Tonic
Connection management creates and configures endpoints
Data transfer delivers data form one endpoint to another
“Exploits the natural functional separation between data delivery and credit management to partition them in components with deparate states
DMA pipelines, etc.


Falcon: A Reliable, Low Latency Hardware Transport
https://dl.acm.org/doi/epdf/10.1145/3718958.3754353
Datacaneters require high performance, with mimnal CPU usage
One trend is HW accelerated transport, such as RDMA over converged Ethernet.
RoCE cons:
Assumes lossless traffic, so handling lossy and reordered traffic is bad
Non trivial changes to fix above
Lack of multipathing
Congestion control (lack of in datapath)
Design Falcon transport, with goals:
Predictable performance
Adaptability to diverse networks, topologies, multi tenancy, heterogeneity
Robust under stress
Support for standard ULP
Operational ease
Explains the architecture and how it supports above 5 goals
Performance evaluation:
Stable goodput under losses, compares well to RoCE
Stable goodput under reordering, compares well to RoCE
Congestion control, as compared to RoCE
Multipath: latency, goodput, scheduling. Etc
HW scalability
Real world application comparison, TCP, etc
Conclusion: HW transport, compatible with standard networks with packet losses and reordering, and path diversity. Provides predictably good performance, while maintaining compatibility with existing applications

RDMA over Commodity Ethernet at Scale
https://dl.acm.org/doi/pdf/10.1145/2934872.2934908
Deploying RDMA for intra network traffic
All the RDMA stuff, so maybe not super relevant to smartNIC


Maglev: A Fast and Reliable Software Network Load Balancer, 2016
https://static.googleusercontent.com/media/research.google.com/en//pubs/archive/44824.pdf
Google implements load balancing to distribute user requests to different service endpoints across multiple servers
They argue for a distributed SW approach:
Concerned with scalability (limited by hw ports)
Availability, redundancy,
Reprogrammability 
Cost of deployment
Requests with VIP are processed by maglev, select a target endpoint, and packet is encapsulated with Generic Routing Encapsulation
Due to concerns with maglev switching mid-stream, and (less so but still a concern) with finite space in tracking space, the authors create a distributed hashing mechanism
Linux kernel overheads introduced significant overhead in kernel <-> userspace, implemented kernel bypass
Performance analysis:
Load balancing performance
Throughput
Kernel bypass effects
Different traffic types
10g vs 40g NIC
Consistent hashing

Aside: where I would argue back on above:
So they argue scalability comes from adding more cpu threads to maglev, but their results show that this hits a limit eventually, capped by NIC performance. So ultimately hardware is the bottleneck and hardware investments are necessary
Azure, etc. have shown that FPGA deployments in widescale networking are doable, can be cost competitive, maintainable, etc.
Throughput performance is defensible, but latency performance less so. Best case scenario they claim 350ns normally, but worst case 50 us delay due to batching, or 300us delay due to full buffers.
Quite obvious, but CPU usage on server – for many reasons this is undesired. I have no metric (of how much cpu usage) from the paper though
The tracking table uses memory on host machines. Similarly to cpu usage this could be undesirable, (as opposed to using FPGA SRAM)
Authors assume one shard per cluster (page 3) could this be looked at?
My questions:
I’m assuming we can’t do load balancing tests… we don’t have the infrastructure for this, so our performance analysis is really just throughput and latency vs software approach
How concerned do I need to be about reprogrammability
TCP should likely be avoided for my project. The paper’s results focus less on UDP and more on TCP. could this be an issue?

https://github.com/xThaid/fpga-lb —
Thoughts after a very quick skim of readme:
Am I going to need a risc-v core, or can I do this with simplified logic
“a consistent hashing algorithm should be used here, but for the sake of simplicity, the hash ring is programmed in a naive way - every entry of a hash ring is specified manually”
Is this what we should be aiming for? Or go for a consistent algo

