import { Component, OnInit } from '@angular/core';
import { UntypedFormGroup } from '@angular/forms';
import { MatDialog } from '@angular/material/dialog';

import { CommonService } from '@geonature_common/service/common.service';

import { CookieService } from 'ng2-cookies';
import { AuthService } from '../../../components/auth/auth.service';
import { ConfigService } from '@geonature/services/config.service';
import { ModuleService } from '@geonature/services/module.service';
import { ActivatedRoute, Router } from '@angular/router';
import { RoutingService } from '@geonature/routing/routing.service';
import { Provider } from '../providers';
import { LoginDialog } from './external-login-dialog';
import { TranslateService } from '@ngx-translate/core';

@Component({
  selector: 'pnx-login',
  templateUrl: 'login.component.html',
  styleUrls: ['./login.component.scss'],
})
export class LoginComponent implements OnInit {
  enable_sign_up: boolean = false;
  enable_user_management: boolean = false;
  external_links: [] = [];
  public disableSubmit = false;
  public enablePublicAccess = null;
  identifiant: UntypedFormGroup;
  password: UntypedFormGroup;
  form: UntypedFormGroup;
  login_or_pass_recovery: boolean = false;
  public APP_NAME = null;
  public authProviders: Array<Provider>;
  public primaryProviders: Array<Provider>;
  public secondaryProviders: Array<Provider>;
  public errorMsg = '';
  public showPassword: boolean = false;
  public helpContactUrl = null;

  constructor(
    public _authService: AuthService, //FIXME : change to private (html must be modified)
    private _commonService: CommonService,
    public config: ConfigService,
    private moduleService: ModuleService,
    private router: Router,
    private route: ActivatedRoute,
    private _routingService: RoutingService,
    public dialog: MatDialog,
    private translate: TranslateService
  ) {
    this.enablePublicAccess = this.config.PUBLIC_ACCESS_USERNAME;
    this.APP_NAME = this.config.appName;
    this.enable_sign_up = this.config['ACCOUNT_MANAGEMENT']['ENABLE_SIGN_UP'] || false;
    this.enable_user_management =
      this.config['ACCOUNT_MANAGEMENT']['ENABLE_USER_MANAGEMENT'] || false;
    this.external_links = this.config['ACCOUNT_MANAGEMENT']['EXTERNAL_LINKS'];
    this.helpContactUrl = this.config['HELP_CONTACT_URL'];
  }

  ngOnInit() {
    // Error message passed via redirect query params after external auth failure.
    const loginError = this.route.snapshot.queryParams['login_error'];
    if (loginError) {
      this.errorMsg = loginError;
    }
    this._authService.getAuthProviders().subscribe((providers) => {
      // is_hidden providers have no browser login
      // flow and must not be shown on the login page.
      this.authProviders = providers.filter((p) => !p.is_hidden);

      // Redirect if the only provider declared isn't the local provider
      if (
        this.authProviders.length === 1 &&
        this.authProviders[0].id_provider !== 'local_provider'
      ) {
        const provider = this.authProviders[0];
        window.location.href = this.getProviderLoginUrl(provider.id_provider);
      } else {
        // Separate primary provider(s) and other provider(s)
        this.primaryProviders = this.authProviders.filter((p) => p.is_secondary !== true);
        this.secondaryProviders = this.authProviders.filter((p) => p.is_secondary === true);
      }
    });
  }

  get hasSecondaryProviders(): boolean {
    return this.secondaryProviders?.length > 0 ? true : false;
  }

  get isLocalProviderOnlyPrimaryProvider(): boolean {
    return this.primaryProviders?.length == 1 &&
      this.primaryProviders[0].id_provider == 'local_provider'
      ? true
      : false;
  }

  async register(form) {
    this._authService.enableLoader();
    const data = await this._authService
      .signinUser(form)
      .toPromise()
      .catch(() => {
        this._authService.handleLoginError();
      });
    this.handleRegister(data);
    this._authService.disableLoader();
  }

  async registerPublic() {
    const data = await this._authService
      .signinPublicUser()
      .toPromise()
      .catch(() => {
        this._authService.handleLoginError();
      });
    this.handleRegister(data);
  }

  loginOrPwdRecovery(data) {
    this.disableSubmit = true;
    this.errorMsg = '';
    this._authService
      .loginOrPwdRecovery(data)
      .subscribe(
        () => {
          this._commonService.translateToaster(
            'info',
            'MyAccount.Messages.PasswordAndLoginRecovery'
          );
        },
        (error) => {
          if (error.status === 400) {
            // Ajouter une clé de traduction
            this.translate
              .get('Authentication.Errors.WrongMailAddress')
              .subscribe((translation) => {
                this.errorMsg = translation;
              });
          } else {
            this.translate.get('Authentication.Errors.UnexpectedError').subscribe((translation) => {
              this.errorMsg = translation;
            });
          }
        }
      )
      .add(() => {
        this.disableSubmit = false;
      });
  }

  async handleRegister(data) {
    if (data) {
      this._authService.manageUser(data);
      const modules = await this.moduleService.loadModules().toPromise();
      await this._routingService.loadRoutes(modules);
      let next = this.route.snapshot.queryParams['next'];
      let route = this.route.snapshot.queryParams['route'];
      // next means redirect to url
      // route means navigate to angular route
      if (next) {
        if (route) {
          window.location.href = next + '#' + route;
        } else {
          window.location.href = next;
        }
      } else if (route) {
        this.router.navigateByUrl(route);
      } else {
        this.router.navigate(['']);
      }
    }
  }

  /**
   * Returns the login URL for a given provider.
   *
   * @param {string} provider_id - The ID of the provider.
   * @return {string} The login URL for the provider.
   */
  getProviderLoginUrl(provider_id: string): string {
    return `${this.config.API_ENDPOINT}/auth/login/${provider_id}`;
  }

  /**
   * Opens a dialog to connect to a specified provider (with is_external activated) .
   *
   * @param {Provider} provider - The provider for which the dialog is opened.
   */
  openDialog(provider) {
    const dialogRef = this.dialog.open(LoginDialog, {
      width: '420px',
      maxWidth: '90vw',
      data: {
        provider: provider,
      },
    });

    const componentInstance: LoginDialog = dialogRef.componentInstance;
    componentInstance.userLogged.subscribe((data) => {
      this.handleRegister(data);
      dialogRef.close();
    });
  }

  togglePasswordVisibility() {
    this.showPassword = !this.showPassword;
  }
}
