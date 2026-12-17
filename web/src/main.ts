import './styles.css';
import { ViewerApp } from './app';
import { Api } from './rest';

void new ViewerApp(new Api()).start();
