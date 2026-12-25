import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { ControllerApp } from './ControllerApp';
import '../styles.css';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <ControllerApp />
  </StrictMode>,
);
