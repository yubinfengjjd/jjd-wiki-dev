import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { installButtonMotion } from './buttonMotion';
import '@fontsource-variable/archivo/index.css';
import './styles.css';
import './apple-theme.css';
import './editorial.css';

installButtonMotion();

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
