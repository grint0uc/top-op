import './styles.css';
import { ViewerApp } from './app';
import { HostTransport } from './transport/host';
import { isStandalone, RestTransport } from './transport/rest';

// Inside a chat host (an iframe) the viewer speaks MCP Apps to the host; opened directly (topop serve /viewer)
// it talks to the local REST API.
const transport = isStandalone() ? new RestTransport() : new HostTransport();
void new ViewerApp(transport).start();
