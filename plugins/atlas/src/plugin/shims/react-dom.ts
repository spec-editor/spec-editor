import {hostGlobals} from '../host-globals';
const ReactDOM=hostGlobals().ReactDOM;
export default ReactDOM;
export const {createPortal,flushSync}=ReactDOM;
