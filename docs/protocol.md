# MyClimate protocol

What is known about the Bonaire MyClimate unit's local protocol. It comes
from captures of one heat/cool unit with two zones and one wall controller
(firmware 1.2.3), and from upstream issues and pull requests.

## Messages

Every message is one XML document with root `<myclimate>`, sent on a
single line with no length prefix. A read may hold part of a message or
several, so the stream is split on `<myclimate` … `</myclimate>`.
